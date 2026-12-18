"""驱动层：把「点一下 / 滑一下 / 截一张图」抽象成 Driver 协议。

当前实现是 IpbDriver（走 CoreDevice 的 UniversalHID，纯 USB，Mac 锁屏也能用）。
Device Hub 合成点击备用通道留到阶段 2。
"""

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

# 用户手机（iPhone 13 Pro）。后续多设备时改成自动发现。
DEFAULT_DEVICE_UDID = "00008110-00092C542286801E"
# CoreDevice UUID：HID 服务只认它，devicectl 的表里打印的是 UDID。
DEFAULT_COREDEVICE_UUID = "3A4CDB07-5505-580A-9123-D716564BCBB8"

# ipb 实测调优：固定 touchscreen service id + 缩短稳定等待，单动作 2.5s → 0.9s。
IPB_ENV = {
    "UHID_SERVICE_ID": "0x101",
    "HIDCTL_WAIT_MS": "150",
    "HIDCTL_QUIET": "1",
}


class DriverError(RuntimeError):
    pass


@dataclass
class Shot:
    """一帧原生截图（已转 8 位 RGB PNG）。"""

    path: Path
    width: int
    height: int
    ts: float


class IpbDriver:
    """通过 ~/.local/bin/ipb 驱动真机。坐标一律用 0..1 归一化值。"""

    def __init__(
        self,
        ipb_path: Path | None = None,
        device: str = DEFAULT_COREDEVICE_UUID,
        udid: str = DEFAULT_DEVICE_UDID,
        action_cooldown: float = 0.35,
    ) -> None:
        self.ipb = str(ipb_path or Path.home() / ".local/bin/ipb")
        self.device = device
        self.udid = udid
        self.cooldown = action_cooldown

    # ---- 低层 ----

    def _run(self, args: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env.update(IPB_ENV)
        t0 = time.time()
        p = subprocess.run(
            [self.ipb, "-s", self.device, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        dt = time.time() - t0
        if p.returncode != 0:
            raise DriverError(
                f"ipb {' '.join(args[:2])} 失败 rc={p.returncode} ({dt:.2f}s): {p.stderr.strip()[:200]}"
            )
        return p

    # ---- 输入 ----

    def tap(self, nx: float, ny: float) -> None:
        self._run(["tap", f"{nx:.4f}", f"{ny:.4f}"])
        time.sleep(self.cooldown)

    def swipe(
        self,
        nx0: float,
        ny0: float,
        nx1: float,
        ny1: float,
        seconds: float = 0.35,
    ) -> None:
        self._run(["swipe", f"{nx0:.4f}", f"{ny0:.4f}", f"{nx1:.4f}", f"{ny1:.4f}", f"{seconds:.2f}"])
        time.sleep(self.cooldown)

    def scroll_up(self, n: int = 1) -> None:
        """列表向后翻页（内容上移）：n 次「中部向上滑」。"""
        for _ in range(n):
            self.swipe(0.5, 0.78, 0.5, 0.24)

    def home(self) -> None:
        try:
            self._run(["home"])
        except DriverError:
            # ipb home 子命令会随版本损坏（missing IndigoHIDButton class）：
            # 退回 iOS 底部上滑手势回主屏，实测等效。
            self.swipe(0.5, 0.99, 0.5, 0.55, seconds=0.25)
            time.sleep(1.2)

    def wake(self) -> None:
        """侧键点一下：唤醒熄屏的机器。注意 ipb 的按键类子命令（home/power/
        lock/wake）在当前版本损坏（missing IndigoHIDButton），失败时静默跳过
        ——亮屏状态下本就无需唤醒。"""
        try:
            self._run(["wake"])
            time.sleep(1.5)
        except DriverError:
            pass

    def launch(self, bundle_id: str) -> None:
        # ipb launch 会先结束已运行实例，冷启动更干净（顺带重置到首页）。
        self._run(["launch", bundle_id])

    # ---- 截图 ----

    def screenshot(self, out_path: Path) -> Shot:
        """devicectl 原生截屏（锁屏也能出图），转 8 位 RGB 后返回。

        设备闲置后第一次调用要重建隧道、可能超时：失败时预热一次再重试。
        """
        out_path.parent.mkdir(parents=True, exist_ok=True)
        raw = out_path.with_suffix(".raw16.png")

        def _capture() -> None:
            try:
                subprocess.run(
                    [
                        "xcrun", "devicectl", "device", "capture", "screenshot",
                        "--device", self.udid, "--destination", str(raw), "--quiet",
                    ],
                    check=True,
                    capture_output=True,
                    timeout=90,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
                # 统一包成 DriverError：调用方（采集/监控）才能给出「连接中断」的清晰提示
                raise DriverError(f"devicectl 截屏失败（设备可能已断开）: {exc}") from exc

        t0 = time.time()
        try:
            _capture()
        except DriverError:
            # 隧道冷启动：预热设备信息后重试一次
            try:
                subprocess.run(
                    ["xcrun", "devicectl", "device", "info", "details",
                     "--device", self.udid, "--quiet", "--timeout", "30"],
                    capture_output=True, timeout=60,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
                pass  # 预热失败也再试一次截屏，把真正的错误抛出去
            _capture()
        from PIL import Image

        with Image.open(raw) as im:
            rgb = im.convert("RGB")
            rgb.save(out_path)
            w, h = rgb.size
        raw.unlink(missing_ok=True)
        return Shot(path=out_path, width=w, height=h, ts=time.time())

    # ---- 设备状态 ----

    def lock_state(self) -> dict:
        p = subprocess.run(
            [
                "xcrun", "devicectl", "device", "info", "lockState",
                "--device", self.udid, "--json-output", "-", "--quiet",
            ],
            capture_output=True, text=True, timeout=30,
        )
        return json.loads(p.stdout).get("result", {})

    def is_connected(self) -> bool:
        """设备是否仍在（lockState 调得通就认为在线）。"""
        try:
            self.lock_state()
            return True
        except Exception:  # noqa: BLE001
            return False


class FakeDriver:
    """离线测试用：不碰设备，只回放预置的截图序列。"""

    def __init__(self, shots: list[Path]) -> None:
        self.shots = list(shots)
        self.taps: list[tuple[float, float]] = []
        self.index = 0

    def tap(self, nx: float, ny: float) -> None:
        self.taps.append((nx, ny))

    def swipe(self, *a: object, **kw: object) -> None:
        pass

    def scroll_up(self, n: int = 1) -> None:
        pass

    def home(self) -> None:
        pass

    def launch(self, bundle_id: str) -> None:
        pass

    def screenshot(self, out_path: Path) -> Shot:
        from PIL import Image

        src = self.shots[min(self.index, len(self.shots) - 1)]
        self.index += 1
        with Image.open(src) as im:
            rgb = im.convert("RGB")
            rgb.save(out_path)
            w, h = rgb.size
        return Shot(path=out_path, width=w, height=h, ts=time.time())

    def lock_state(self) -> dict:
        return {"passcodeRequired": False}

    def is_connected(self) -> bool:
        return True
