"""离线单元测试：四个平台的文本解析与卡片版式。不跑 OCR、不碰设备。

版式来自 2026-12-13 实机截图（tools/order_capture/data/samples_native/ 与探索截图）。
"""

from datetime import datetime

import pytest

from order_watch import hellobike as hb
from order_watch import textparse as tp
from order_watch.appbase import card_anchors, split_place
from order_watch.hellobike import HelloBikeTemplate
from order_watch.dida import DidaTemplate
from order_watch.didi import DidiTemplate
from order_watch.amap import AmapTemplate
from order_watch.observer import Observation, OcrLine, Shot

NOW = datetime(2026, 12, 13, 15, 0)
HB = HelloBikeTemplate()
DIDA = DidaTemplate()
DIDI = DidiTemplate()
AMAP = AmapTemplate()


def L(text: str, x: float, y: float, h: float = 0.02) -> OcrLine:
    return OcrLine(text=text, x=x, y=y, w=0.02, h=h, score=1.0)


def obs(lines: list[OcrLine], platform: str = "hellobike") -> Observation:
    return Observation(shot=Shot(path=None, width=1170, height=2532, ts=0.0), lines=lines, platform=platform)  # type: ignore[arg-type]


# ---------------------------------------------------------------- 文本工具

def test_time_window_variants():
    assert tp.resolve_window("今天15:45-15:55", NOW) == ("2026-12-13 15:45", "2026-12-13 15:55")
    assert tp.resolve_window("明天17:00-17:10", NOW) == ("2026-12-14 17:00", "2026-12-14 17:10")
    assert tp.resolve_window("明天22:00", NOW) == ("2026-12-14 22:00", "")
    assert tp.resolve_window("12月15日20:50-21:00", NOW) == ("2026-12-15 20:50", "2026-12-15 21:00")
    assert tp.resolve_window("今天16:40", NOW) == ("2026-12-13 16:40", "")
    assert tp.resolve_window("今天10:00", NOW) == ("2026-12-14 10:00", "")
    # 高德的时间带空格「明天 01:25-01:40」
    assert tp.resolve_window("距你12.5km 明天 01:25-01:40", NOW) == ("2026-12-14 01:25", "2026-12-14 01:40")


def test_split_place_variants():
    assert split_place("•距你4.4km 乌江客运站(西北门)") == ("乌江客运站(西北门)", 4.4)
    assert split_place("• 29.9km 山水田园") == ("山水田园", 29.9)          # 嘀嗒：距离在前
    assert split_place("南京传媒学院(6号门) 37.1km") == ("南京传媒学院(6号门)", 37.1)
    assert split_place("• 南京｜江宁区") == ("南京｜江宁区", None)          # 嘀嗒：仅区名
    assert split_place("• 鼓楼区・湖南路") == ("鼓楼区・湖南路", None)


def test_fingerprint_truncation_and_norm():
    a = tp.fingerprint("hellobike", "trip", "2026-12-14 17:00", "咖居酒店（江宁东山汽车…", "溧水区・永阳", 39.5)
    b = tp.fingerprint("hellobike", "trip", "2026-12-14 17:00", "咖居酒店(江宁东山汽车", "溧水区·永阳", 39.5)
    assert a == b


def test_match_gate():
    from order_watch.navigator import passes_match_gate

    assert passes_match_gate(85, 80) is True
    assert passes_match_gate(80, 80) is True
    assert passes_match_gate(30, 80) is False
    assert passes_match_gate(None, 80) is True  # 同城/跨城无百分比


# ---------------------------------------------------------------- 哈啰

def _hb_tongcheng_lines() -> list[OcrLine]:
    return [
        L("10:23", 0.10, 0.033),                       # 状态栏时钟，必须被忽略
        L("同城订单", 0.20, 0.105), L("跨城订单", 0.46, 0.105),
        L("今天15:45-15:55", 0.06, 0.274, 0.025),
        L("•距你4.4km 乌江客运站(西北门)", 0.06, 0.31),
        L("•鼓楼区・湖南路", 0.06, 0.345),
        L("世贸中心大厦-西南门", 0.09, 0.375),
        L("35.8元", 0.78, 0.33, 0.03),
        L("舒适拼35.6元", 0.75, 0.36),
        L("含接单奖励8.1元", 0.72, 0.385),
        L("1人 独享 舒适拼 拼座 已预付 成长值加成", 0.07, 0.42, 0.015),
    ]


def test_hellobike_tongcheng_card():
    ob = obs(_hb_tongcheng_lines())
    cards = HB.parse_cards(ob, NOW, "tongcheng")
    assert len(cards) == 1
    c = cards[0]
    assert c.depart_start == "2026-12-13 15:45" and c.depart_end == "2026-12-13 15:55"
    assert c.origin == "乌江客运站(西北门)" and c.origin_dist_km == 4.4
    assert c.dest == "鼓楼区・湖南路" and c.dest_address == "世贸中心大厦-西南门"
    assert c.price_yuan == 35.8 and c.price2_yuan == 35.6 and c.bonus_yuan == 8.1
    assert c.seat == "可独可拼" and c.degraded == []


def test_hellobike_classify():
    assert HB.classify(obs([L("顺路订单", 0.4, 0.08), L("85%以上顺路", 0.1, 0.17), L("智能排序", 0.1, 0.36)])) == "trip_orders"
    assert HB.classify(obs([L("顺路订单", 0.4, 0.08), L("智能排序", 0.1, 0.14)])) == "trip_orders"
    assert HB.classify(obs([L("同城订单", 0.2, 0.105), L("跨城订单", 0.46, 0.105), L("常用路线", 0.7, 0.105)])) == "list"
    assert HB.classify(obs([L("邀请车主", 0.3, 0.3), L("立即参与", 0.4, 0.62)])) == "popup_launch"
    # 车主页快捷图标有「奖励中心」，不能判成 reward
    owner = obs([L("发布并搜索", 0.5, 0.41), L("你将从", 0.1, 0.18), L("奖励中心", 0.26, 0.69), L("邀请有奖", 0.9, 0.9)])
    assert HB.classify(owner) == "owner"
    assert HB.classify(obs([L("奖励中心", 0.5, 0.09), L("邀请有奖", 0.1, 0.3), L("券包套餐", 0.3, 0.3)])) == "reward"


def test_hellobike_katakana_dot_dest():
    lines = [
        L("今天16:40", 0.07, 0.264, 0.025),
        L("•马鞍山市・和县", 0.06, 0.304),
        L("戈村 7.1km", 0.09, 0.329),
        L("・滁州市・全椒县", 0.06, 0.362),
        L("国耀新加坡城（西门）", 0.09, 0.387),
        L("38.5元", 0.78, 0.333, 0.029),
        L("含接单奖励2.7元", 0.71, 0.363),
        L("1人 拼座 已预付 超守信乘客 不承担高速费", 0.07, 0.432, 0.015),
    ]
    ob = obs(lines)
    (c,) = HB.parse_cards(ob, NOW, "kuacheng")
    assert c.origin == "马鞍山市・和县" and c.dest == "滁州市・全椒县"
    assert c.origin_address == "戈村 7.1km" and c.dest_address == "国耀新加坡城（西门）"
    assert c.seat == "拼座"


# ---------------------------------------------------------------- 嘀嗒

def test_dida_shinei_card():
    """嘀嗒市内卡：•距你 在起点行，终点是「区・地址」同行。"""
    lines = [
        L("智能听单｜ 设置", 0.51, 0.849),                       # 悬浮条（不属于卡片）
        L("明天00:10-00:20", 0.24, 0.714, 0.025),
        L("•距你11.1km 江宁区禄口机…场G区（B1层）", 0.37, 0.753),
        L("¥40.63", 0.84, 0.753, 0.028),
        L("•江宁区・上坊 东麒佳苑-东南门", 0.29, 0.776),
        L("现金补贴1.93元", 0.83, 0.782),
        L("1人 独享 已支付 不承担高速费", 0.30, 0.811, 0.016),
    ]
    ob = obs(lines, "dida")
    (c,) = DIDA.parse_cards(ob, NOW, "shinei")
    assert c.depart_start == "2026-12-14 00:10" and c.depart_end == "2026-12-14 00:20"
    assert c.origin == "江宁区禄口机…场G区（B1层）" and c.origin_dist_km == 11.1
    assert c.dest == "江宁区・上坊 东麒佳苑-东南门"
    assert c.price_yuan == 40.63 and c.bonus_yuan == 1.93
    assert c.seat == "独享"


def test_dida_kuacheng_region_then_address():
    """嘀嗒跨城卡：圆点行只有区名，地址在下一行 → 合并成「区名 地址」。"""
    lines = [
        L("明天00:30-00:45", 0.24, 0.402, 0.025),
        L("• 南京｜江宁区", 0.19, 0.439),
        L("未来科技城上秦…创客公寓-西南门 30.4km", 0.41, 0.466),
        L("• 潍坊｜临朐县", 0.19, 0.488),
        L("东城街道文汇初中-西门", 0.27, 0.511),
        L("¥282.5", 0.84, 0.501, 0.028),
        L("1人 合拼", 0.16, 0.542, 0.016),
    ]
    ob = obs(lines, "dida")
    (c,) = DIDA.parse_cards(ob, NOW, "kuacheng")
    assert c.origin == "南京｜江宁区 未来科技城上秦…创客公寓-西南门"
    assert c.origin_dist_km == 30.4
    assert c.dest == "潍坊｜临朐县 东城街道文汇初中-西门"
    assert c.price_yuan == 282.5 and c.seat == "拼座"


def test_dida_group_card_skipped():
    """优选合拼聚合卡不入库。"""
    lines = [
        L("12月18日11:45-1…", 0.27, 0.308, 0.025),
        L("85%顺路", 0.57, 0.307),
        L("2单｜共2人", 0.15, 0.340),
        L("含奖励¥126.1", 0.81, 0.333),
    ]
    ob = obs(lines, "dida")
    (c,) = DIDA.parse_cards(ob, NOW, "kuacheng")
    assert c.skip is True


def test_dida_route_card_with_match():
    """嘀嗒常用路线卡：锚点带百分比，目的地行距离在前。"""
    lines = [
        L("路线2", 0.13, 0.147), L("开启自动抢单", 0.45, 0.151), L("路线1", 0.69, 0.145),
        L("明天17:55-18:25 70%顺路", 0.32, 0.323, 0.025),
        L("•距你11.6km T1航站楼-P1停…地下通道2号出口", 0.40, 0.362),
        L("¥50.2", 0.85, 0.379, 0.028),
        L("• 29.9km 山水田园", 0.20, 0.389),
        L("1人 独享 已支付 愿协商高速费", 0.31, 0.421, 0.016),
    ]
    ob = obs(lines, "dida")
    cards = DIDA.parse_cards(ob, NOW, "route")
    assert len(cards) == 1  # 路线芯片行不是卡片
    c = cards[0]
    assert c.match_pct == 70 and c.depart_start == "2026-12-14 17:55"
    assert c.origin == "T1航站楼-P1停…地下通道2号出口" and c.origin_dist_km == 11.6
    assert c.dest == "山水田园" and c.dest_dist_km == 29.9
    assert c.seat == "独享"


def test_dida_detail():
    lines = [
        L("距上车点26.6公里，28分钟", 0.40, 0.404, 0.022),
        L("明天00:30-00:45", 0.25, 0.580, 0.025),
        L("• 南京・未来科技客公寓-西南门 26.6km", 0.39, 0.609),
        L("¥282.5.", 0.82, 0.629, 0.028),
        L("•潍坊・东城街道文汇初中-西门", 0.33, 0.634),
        L("1人 合拼 订单里程597.8km", 0.26, 0.671, 0.016),
        L("尾号**59", 0.30, 0.735),
        L("顺路接上乘客", 0.50, 0.92),
    ]
    ob = obs(lines, "dida")
    assert DIDA.classify(ob) == "detail"
    d = DIDA.parse_detail(ob, NOW)
    assert d["pickup_dist_km"] == 26.6 and d["pickup_eta_min"] == 28
    assert d["depart_start"] == "2026-12-14 00:30"
    assert d["origin_full"] == "南京・未来科技客公寓-西南门"
    assert d["dest_full"] == "潍坊・东城街道文汇初中-西门"
    assert d["price_yuan"] == 282.5 and d["order_mileage_km"] == 597.8
    assert d["passenger_tail"] == "59"


# ---------------------------------------------------------------- 滴滴

def test_didi_card():
    """滴滴卡：时间与「距你」同行但拆成两行；终点行用 ● 实心圆。"""
    lines = [
        L("距你10.5km", 0.18, 0.607),
        L("今天23:40-23:55", 0.47, 0.607, 0.025),
        L("• 南京市・江宁区禄口机场-T1-P1..", 0.37, 0.645),
        L("含膨胀奖13.89元", 0.81, 0.669),
        L("106.46元", 0.82, 0.688, 0.028),
        L("● 镇江市・扬中市鸣翠山庄-西门", 0.33, 0.692),
        L("订单里程120.9km", 0.21, 0.730),
        L("2人愿拼", 0.26, 0.789, 0.016),
        L("邀请同行", 0.80, 0.788),
    ]
    ob = obs(lines, "didi")
    cards = DIDI.parse_cards(ob, NOW, "kuacheng")
    assert len(cards) == 1
    c = cards[0]
    assert c.depart_start == "2026-12-13 23:40" and c.depart_end == "2026-12-13 23:55"
    assert c.origin == "南京市・江宁区禄口机场-T1-P1.."
    assert c.dest == "镇江市・扬中市鸣翠山庄-西门"
    assert c.origin_dist_km == 10.5
    assert c.price_yuan == 106.46 and c.bonus_yuan == 13.89
    assert c.seat == "拼座" and c.tags == ["2人愿拼"]


def test_didi_detail():
    lines = [
        L("接送乘客预估总用时2小时", 0.34, 0.070),
        L("距乘客13.2km 19分钟", 0.17, 0.324),
        L("今天23:40-23:55", 0.23, 0.592, 0.025),
        L("• 南京市・禄口机场-T1-P1停车场-旅客通道1..", 0.44, 0.631),
        L("10.5km", 0.88, 0.634),
        L("• 镇江市・鸣翠山庄-西门", 0.26, 0.661),
        L("含膨胀奖13.89元", 0.83, 0.687),
        L("• 106.46元", 0.81, 0.714, 0.028),          # 价格行带圆点前缀，不能当地名
        L("订单里程120.9km", 0.19, 0.724),
        L("2人愿拼｜尾号**79", 0.31, 0.780, 0.016),
        L("候补接单", 0.50, 0.905),
    ]
    ob = obs(lines, "didi")
    assert DIDI.classify(ob) == "detail"
    d = DIDI.parse_detail(ob, NOW)
    assert d["pickup_dist_km"] == 13.2 and d["pickup_eta_min"] == 19
    assert d["depart_start"] == "2026-12-13 23:40"
    assert d["origin_full"] == "南京市・禄口机场-T1-P1停车场-旅客通道1.."
    assert d["dest_full"] == "镇江市・鸣翠山庄-西门"
    assert d["price_yuan"] == 106.46
    assert d["order_mileage_km"] == 120.9 and d["passenger_tail"] == "79"


# ---------------------------------------------------------------- 高德

def test_amap_card():
    """高德卡：「距你+时间」同行；区名行(无点)+点行地址 交替。"""
    lines = [
        L("距你12.5km 明天 01:25-01:40", 0.37, 0.442, 0.025),
        L("南京市・江宁区", 0.22, 0.479),
        L("•T1航站楼-P1停车场-地下通道2号…", 0.36, 0.491),
        L("46.95元", 0.83, 0.503, 0.028),
        L("含车费膨胀9.2元", 0.82, 0.533),
        L("无湖市•鸠江区", 0.21, 0.539),
        L("•鸠江区万春街道木龙木", 0.25, 0.547),
        L("订单里程74.9km", 0.18, 0.594),
        L("1人・拼座", 0.25, 0.648, 0.016),
        L("邀请同行", 0.81, 0.651),
    ]
    ob = obs(lines, "amap")
    cards = AMAP.parse_cards(ob, NOW, "kuacheng")
    assert len(cards) == 1
    c = cards[0]
    assert c.depart_start == "2026-12-14 01:25" and c.depart_end == "2026-12-14 01:40"
    assert c.origin == "南京市・江宁区 T1航站楼-P1停车场-地下通道2号…"
    assert c.origin_dist_km == 12.5
    assert c.dest == "无湖市•鸠江区 鸠江区万春街道木龙木"
    assert c.price_yuan == 46.95 and c.bonus_yuan == 9.2
    assert c.seat == "拼座"


def test_amap_detail():
    lines = [
        L("全程87.4km 预估用时1小时49分", 0.55, 0.076),
        L("距乘客12.5km18分钟", 0.60, 0.124),
        L("明天 01:25-01:40订单里程74.9km", 0.41, 0.485, 0.025),
        L("距你12.5km 南京市・江宁区", 0.33, 0.523),
        L("• T1航站楼-P1停车场-地下通道2", 0.33, 0.547),
        L("◎46.95元", 0.81, 0.560, 0.028),
        L("含车费膨胀9.2元", 0.83, 0.588),
        L("芜湖市・鸠江区", 0.22, 0.603),
        L("•鸠江区万春街道木龙村", 0.25, 0.615),
        L("尾号**68・1人・拼座", 0.34, 0.714, 0.016),
        L("邀请同行", 0.50, 0.914),
    ]
    ob = obs(lines, "amap")
    assert AMAP.classify(ob) == "detail"
    d = AMAP.parse_detail(ob, NOW)
    assert d["pickup_dist_km"] == 12.5 and d["pickup_eta_min"] == 18
    assert d["depart_start"] == "2026-12-14 01:25" and d["depart_end"] == "2026-12-14 01:40"
    assert d["origin_full"] == "南京市・江宁区 T1航站楼-P1停车场-地下通道2"
    assert d["dest_full"] == "芜湖市・鸠江区 鸠江区万春街道木龙村"
    assert d["price_yuan"] == 46.95 and d["order_mileage_km"] == 74.9
    assert d["passenger_tail"] == "68" and d["seat"] == "拼座"


# ---------------------------------------------------------------- 安全区

def test_safety_rejects_order_buttons():
    import pytest
    from order_watch import safety

    safety.check_tap(0.20, 0.305, "今天16:30-16:50", "list")
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.80, 0.93, "立即抢单", "detail")
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.50, 0.867, "自动抢单", "list")
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.30, 0.50, "邀请同行", "list")
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.86, 0.72, "刷新", "list")
    # 嘀嗒详情底部「顺路接上乘客」全宽按钮（模板危险区）
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.50, 0.92, "顺路接上乘客", "detail", zones=DIDA.danger_zones("detail"))
    # 滴滴底部「候补接单」
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.50, 0.905, "候补接单", "detail", zones=DIDI.danger_zones("detail"))


def test_amap_shinei_card_inline_dot():
    """高德市内卡：「区・地址」行内自带点，起点终点各一行。"""
    lines = [
        L("距你9.4km 12月13日 23:40- 23:55", 0.06, 0.847, 0.02),
        L("区・南京禄口国际机场出租车..", 0.17, 0.883),
        L("24.95元", 0.72, 0.885, 0.024),
        L("区•紫枫雅苑（东门）", 0.17, 0.917),
        L("拼座18.57元", 0.73, 0.916),
        L("订单里程19km 已支付", 0.07, 0.953, 0.014),
    ]
    ob = obs(lines, "amap")
    cards = [c for c in AMAP.parse_cards(ob, NOW, "shinei") if c.depart_start]
    assert len(cards) == 1
    c = cards[0]
    # 市内卡：起终点行内自带「区・/区•」前缀，各成一条
    assert c.depart_start == "2026-12-13 23:40"
    assert c.origin == "区・南京禄口国际机场出租车.."
    assert c.dest == "区•紫枫雅苑（东门）"
    assert c.price_yuan == 24.95 and c.price2_yuan == 18.57


def test_truncation_trigger():
    """详情触发条件：地名含省略号（末尾截断或中间被 App 掐段）就进详情。"""
    from order_watch.appbase import is_truncated

    assert is_truncated("江苏第二师范学院石…") is True
    assert is_truncated("南京禄口国际机..") is True
    # 中间省略号：长地名被掐中段展示（2026-12-18 用户反馈此类也要进详情）
    assert is_truncated("江苏第二师范…湫校区）-北门") is True
    assert is_truncated("南京禄口国际‥机场T2") is True
    assert is_truncated("好想来零食乐园(南京江宁区通淮街店)..的") is True
    # 中文字符间的单个「.」= 省略号被 OCR 读成一点（数字/外文的点不受影响）
    assert is_truncated("南京航空航天大.学院-西南17") is True
    assert is_truncated("溧水区・万达广场（南京溧水店）") is False
    assert is_truncated("滁州市・全椒县") is False
    assert is_truncated("1单元202室") is False   # 单个句点不算
    assert is_truncated("") is False


def test_cross_year_date():
    """12 月中的「1月1日」是跨年未来单，不能当过期丢弃。"""
    from order_watch import textparse as tp

    now = datetime(2026, 12, 17, 21, 0)
    assert tp.resolve_window("1月1日00:30-01:30", now) == ("2027-01-01 00:30", "2027-01-01 01:30")
    assert tp.resolve_window("1月1日00:30", now) == ("2027-01-01 00:30", "")
    # 久远的过去月日（+1 年超出 60 天窗）仍丢弃
    assert tp.resolve_window("12月3日20:00", now) is None
    # 今年内的正常月日不受影响
    assert tp.resolve_window("12月20日08:00-09:00", now) == ("2026-12-20 08:00", "2026-12-20 09:00")


def test_detail_matches():
    """详情内容复核：点偏打开邻单详情时不得覆盖卡片文本（订单 5 的教训）。"""
    from order_watch.appbase import detail_matches

    c = _card_mock(origin="江苏第二师范.湫校区）-北门", dest="西善花苑祥和园", depart_start="2026-12-18 12:00")
    # 同一单的详情：截断前缀能对上
    assert detail_matches(c, {"origin_full": "江苏第二师范学院(石湫校区)-北门", "dest_full": "西善花苑祥和园南区",
                              "depart_start": "2026-12-18 12:00"}) is True
    # 邻单详情：起点完全不同 → 拒绝
    assert detail_matches(c, {"origin_full": "南京南站-南进站口", "dest_full": "",
                              "depart_start": "2026-12-18 12:00"}) is False
    # 时刻不符 → 拒绝
    assert detail_matches(c, {"origin_full": "江苏第二师范学院(石湫校区)-北门", "dest_full": "西善花苑祥和园",
                              "depart_start": "2026-12-18 11:50"}) is False
    # 详情解析不出可对字段 → 放行（不丢证据）
    assert detail_matches(c, {}) is True

    # 带城市前缀的卡 vs 没有前缀的详情（真机误伤案例）：剥前缀 + 短前缀互相包含后是同一单
    c2 = _card_mock(origin="南京｜江宁区 南京禄口国际机", dest="马鞍山｜含山县 祁门村",
                    depart_start="2026-12-19 12:45")
    assert detail_matches(c2, {"origin_full": "南京•南京禄口.站楼", "dest_full": "马鞍山・祁门村［公交站］",
                               "depart_start": "2026-12-19 12:45"}) is True
    # 真串卡：完全无关的地点 → 拒绝
    assert detail_matches(c2, {"origin_full": "西善花苑祥和园南区", "dest_full": "",
                               "depart_start": "2026-12-19 12:45"}) is False


def _card_mock(origin: str, dest: str, depart_start: str) -> "Card":
    from order_watch.appbase import Card

    return Card(anchor=L(origin, 0.1, 0.4), origin=origin, dest=dest, depart_start=depart_start)


def test_cut_card_skip():
    """屏幕底缘残卡（起终点一个都没有）不落库，带价也不例外；只缺一端的仍保留。"""
    from order_watch.appbase import Card, is_cut_card

    a = L("明天06:15", 0.1, 0.85)
    mk = lambda **kw: Card(anchor=a, depart_start="2026-12-18 06:15", **kw)  # noqa: E731
    assert is_cut_card(mk(price_yuan=45.96)) is True
    assert is_cut_card(mk()) is True
    assert is_cut_card(mk(origin="星悦影院", price_yuan=45.96)) is False


# ---------------------------------------------------------------- 行程页（trip，2026-12-17 实机）

def test_match_pct_clamp_glued():
    """OCR 粘连：时间尾数和百分比挤在一起（「…15:45 65%顺路」→「4565%顺路」）取模还原。"""
    assert tp.match_pct("明天15:25-15:45 65%顺路") == 65
    assert tp.match_pct("明天15:25-15:45 565%顺路") == 65
    assert tp.match_pct("12月24日00:25-00:55 70%顺路") == 70
    assert tp.match_pct("100%顺路") == 100


def test_dida_trip_page_classify_and_anchors():
    """嘀嗒行程页：自选单/合拼单 Tab；行程卡行（含路线箭头）不能当订单卡。"""
    lines = [
        L("行程1添加", 0.28, 0.071),
        L("明天17:40-18:40｜南京·…→马鞍山·…", 0.42, 0.148),   # 行程卡首行，含 →
        L("自动抢单", 0.23, 0.192),
        L("顺路度80%以上／起点10km以内／最多接2単", 0.43, 0.248),
        L("自选单216", 0.088, 0.372), L("合拼单", 0.204, 0.374),
        L("12月23日17:00-17:10 65%顺路", 0.06, 0.435, 0.024),
        L("•南京｜江宁区", 0.06, 0.467),
        L("禄口机场-T2-P2停车场-二层 11.0km", 0.09, 0.495),
        L("•马鞍山｜当涂县", 0.06, 0.52),
        L("马鞍山八十六医院 38.3km", 0.09, 0.548),
        L("¥41.59", 0.78, 0.505, 0.03),
        L("现金补贴2.35元", 0.75, 0.535),
        L("1人", 0.10, 0.58), L("合拼", 0.20, 0.58), L("已支付", 0.32, 0.58),
    ]
    ob = obs(lines, "dida")
    assert DIDA.classify(ob) == "trip_list"
    assert "trip_list" in DIDA.list_pages
    cards = [c for c in DIDA.parse_cards(ob, NOW, "trip") if c.depart_start]
    assert len(cards) == 1          # 行程卡行被箭头过滤，只剩订单卡
    c = cards[0]
    assert c.depart_start == "2026-12-23 17:00" and c.match_pct == 65
    assert c.origin.startswith("南京｜江宁区") and c.dest.startswith("马鞍山｜当涂县")
    assert c.price_yuan == 41.59


def test_dida_trip_return_popup_zones():
    """嘀嗒行程页危险区：自动抢单开关区全封；挽留弹窗只封右半（仍要返回在左半可点）。"""
    import order_watch.safety as safety

    zones = DIDA.danger_zones("trip_list")
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.50, 0.21, "自动抢单开关", "trip_list", zones=zones)
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.65, 0.905, "开启自动抢单", "trip_list", zones=zones)
    # 左半「仍要返回」不拦
    assert safety.check_tap(0.20, 0.905, "仍要返回", "trip_list", zones=zones) is None


def test_didi_trip_page_split_match_pct():
    """滴滴行程页：顺路度与时间同行但被 OCR 拆两段（y 相同 cx 不同）。"""
    lines = [
        L("选择乘客邀请同行", 0.30, 0.085),
        L("开启自动抢单", 0.85, 0.142),
        L("今天20:00", 0.20, 0.192),
        L("海乐城-…", 0.35, 0.192), L("→", 0.48, 0.192), L("江苏斯坦福…", 0.60, 0.192),
        L("智能推荐", 0.13, 0.305), L("过滤限行订单", 0.37, 0.305),
        L("70%顺路", 0.157, 0.375),
        L("今天19:00-19:15", 0.398, 0.375, 0.024),
        L("•南京市・溧水区肥猫电竞(南…", 0.06, 0.411),
        L("4.0km", 0.678, 0.414),
        L("● 镇江市・句容市句容聚仙舍…", 0.06, 0.459),
        L("41.7km", 0.670, 0.462),
        L("含平台奖3元", 0.836, 0.436),
        L("23.4元", 0.849, 0.456, 0.028),
        L("订单里程30.0km", 0.204, 0.498), L("已支付", 0.398, 0.496),
        L("1人愿拼", 0.20, 0.545),
    ]
    ob = obs(lines, "didi")
    assert DIDI.classify(ob) == "trip_list"
    cards = [c for c in DIDI.parse_cards(ob, NOW, "trip") if c.depart_start]
    assert len(cards) == 1          # 行程条各行含 →，被过滤
    c = cards[0]
    assert c.depart_start == "2026-12-13 19:00"
    assert c.match_pct == 70        # 拆段行的顺路度兜底
    assert c.origin.startswith("南京市・溧水区肥猫电竞") and c.dest.startswith("镇江市・句容市")
    assert c.price_yuan == 23.4 and c.bonus_yuan == 3.0
    # 推荐单没有顺路度 → None（不套门槛）
    assert DIDI.danger_zones("trip_list")  # 右上抢单胶囊区存在


def test_amap_trip_page_two_row_anchor():
    """高德行程页：顺路度行与时间行拆两行；起终点两行都带点，不能并进起点。"""
    lines = [
        L("<正在寻找顺路乘客…", 0.307, 0.073),
        L("智能排序", 0.143, 0.131), L("时间筛选", 0.503, 0.130), L("高级筛选", 0.803, 0.131),
        L("今天 20:00｜海乐城(2号门) → 江苏斯坦福…", 0.42, 0.198),   # 行程条，含 →
        L("⚡自动抢单(5次)", 0.20, 0.152),
        L("85%顺路 · 距你1.7km", 0.269, 0.363, 0.021),
        L("今天 21:15", 0.160, 0.397, 0.019),
        L("。 溧水区・永民手作(溧水通济街店)东侧", 0.374, 0.429),     # 圆点被 OCR 读成「。」
        L("13.86元", 0.836, 0.425, 0.031),
        L("• 溧水区・南京城市职业学院溧…", 0.321, 0.461),
        L("6km", 0.668, 0.462),
        L("订单里程10km 已支付", 0.17, 0.497),
        L("1人・拼座", 0.252, 0.551),
        L("立即同行", 0.816, 0.552),
    ]
    ob = obs(lines, "amap")
    assert AMAP.classify(ob) == "trip_list"
    cards = [c for c in AMAP.parse_cards(ob, NOW, "trip") if c.depart_start]
    assert len(cards) == 1
    c = cards[0]
    assert c.depart_start == "2026-12-13 21:15" and c.depart_end == ""   # 无结束时间
    assert c.match_pct == 85                     # 回看锚点上一行
    assert c.origin_dist_km == 1.7               # 距离同样从上一行合并
    assert c.origin.startswith("溧水区・永民手作")
    assert c.dest.startswith("溧水区・南京城市职业学院")   # 两条带点行各自成条
    assert c.price_yuan == 13.86 and c.seat == "拼座"
    # 行程条/操作行不产卡
    assert all("海乐城" not in (x.origin or "") for x in cards)


def test_hellobike_popup_promo():
    """哈啰领券类营销弹窗盖在列表页上层：判 popup_promo（优先于底层 Tab 行的 list 判定）。"""
    lines = [
        L("顺风车", 0.242, 0.068), L("打车", 0.417, 0.068),
        L("天降大红包", 0.494, 0.261, 0.038),
        L("30元首单券-活动站专享", 0.491, 0.451),
        L("20元首单券-活动站专享", 0.491, 0.529),
        L("立即领取", 0.497, 0.648, 0.026),
        L("同城订单", 0.14, 0.765), L("跨城订单", 0.36, 0.765), L("常用路线", 0.60, 0.765),
        L("自动听单", 0.50, 0.86),
    ]
    ob = obs(lines, "hellobike")
    assert HB.classify(ob) == "popup_promo"
    # 弹窗关闭按钮在基础危险区之外（check_tap 放行），「立即领取」文字含禁词被拦
    import order_watch.safety as safety

    assert safety.check_tap(0.499, 0.758, "关闭红包弹窗", "popup_promo") is None
    with pytest.raises(safety.SafetyError):
        safety.check_tap(0.499, 0.648, "立即领取", "popup_promo")


def test_sweep_stops_when_screens_identical(tmp_path, capsys):
    """到底标记被悬浮条遮挡（哈啰「没有更多新单」被「自动听单」盖住）时，
    连续多屏卡片内容不变也要停，不能划满 max_swipes。"""
    from pathlib import Path

    from order_watch.driver import FakeDriver
    from order_watch.navigator import Navigator
    from order_watch.store import Store

    sample = Path("/Users/a123/code/enroute/tools/order_capture/data/samples_native/hellobike/list_tongcheng.png")
    assert sample.exists()
    drv = FakeDriver([sample] * 6)   # 每一屏都是同一张图 = 滚动无效
    store = Store(tmp_path / "db.sqlite")
    sid = store.start_session(device="test", app=HB.bundle_id, modes=["tongcheng"], params={})
    frames = tmp_path / "frames"
    frames.mkdir(parents=True)
    nav = Navigator(drv, HB, store, sid, frames,
                    enter_details=False, min_match=0, max_swipes=14, verbose=True)
    nav.now = NOW
    ok = nav.sweep_list_screen("tongcheng")
    assert ok is True
    out = capsys.readouterr().out
    assert "连续两屏内容不变，视为到底" in out
    assert nav.seq <= 4              # 远没划满 14 屏
    assert nav.last_fps              # 内容确实被解析入库了


def test_route_chip_discovery():
    """四家 route 页的路线芯片发现：带区 + 正则 + 噪声（管理/胶囊/概要行箭头）排除。"""
    hb_lines = [
        L("常用路线", 0.706, 0.106),
        L("公司到溧水18:10", 0.417, 0.166),
        L("文江湾新…", 0.075, 0.191),          # 横滑被裁的芯片
        L("江苏斯坦福…一南京溧水万…", 0.500, 0.191),   # 选中芯片的概要行（含「一」）
        L("管理", 0.885, 0.188),
        L("智能排序", 0.206, 0.241),
    ]
    chips = HB.route_chips(obs(hb_lines, "hellobike"))
    assert [c[0] for c in chips] == ["公司到溧水18:10", "文江湾新…"]
    assert chips[1][1][0] < 0.15              # 被裁芯片的点击点贴左缘

    dida_lines = [
        L("常用路线", 0.832, 0.09),
        L("路线 2", 0.12, 0.152),
        L("开启自动抢单", 0.45, 0.155),        # 芯片盒右上角胶囊：噪声排除
        L("周六 · 18:00-18:40 出发", 0.22, 0.185),
        L("路线 1", 0.68, 0.152),
    ]
    chips = DIDA.route_chips(obs(dida_lines, "dida"))
    assert [c[0] for c in chips] == ["路线 2", "路线 1"]
    assert all(pos[0] <= 0.42 for _, pos in chips)   # x 钳制避开胶囊

    didi_lines = [
        L("常用路线订单", 0.832, 0.44),
        L("下班 18:10出发", 0.18, 0.505),
        L("公司到溧水 18:10出发", 0.73, 0.505),
        L("编辑", 0.95, 0.52),
        L("黑科技 更高效", 0.85, 0.605),       # 轮播胶囊：噪声排除
        L("正在寻找乘客…", 0.30, 0.08),        # 行程卡（带区之外）
    ]
    chips = DIDI.route_chips(obs(didi_lines, "didi"))
    assert [c[0] for c in chips] == ["下班 18:10出发", "公司到溧水 18:10出发"]

    amap_lines = [
        L("市内订单", 0.160, 0.071), L("跨城订单", 0.437, 0.070), L("常用路线订单", 0.822, 0.071),
        L("公司到溧水 18:10 工作日", 0.277, 0.138),
        L("下班 18:10F", 0.873, 0.139),        # 横滑被裁芯片
        L("江苏斯坦…公司（南门）一 万达厂…溧水店）", 0.354, 0.169),   # 概要行
        L("刷新", 0.90, 0.16),
    ]
    chips = AMAP.route_chips(obs(amap_lines, "amap"))
    assert [c[0] for c in chips] == ["公司到溧水 18:10 工作日", "下班 18:10F"]


def test_relocate_route_chip_finds_label():
    """切换芯片前的新鲜定位：按标签找行；找不到返回 None（放弃本次点击）。"""
    lines = [
        L("常用路线订单", 0.832, 0.44),
        L("下班 18:10出发", 0.18, 0.505),
        L("公司到溧水 18:10出发", 0.73, 0.505),
    ]
    ob = obs(didi_lines := lines, "didi")
    f = DIDI.relocate_route_chip("公司到溧水 18:10出发")
    assert f(ob) is not None
    assert f(ob)[0] > 0.5
    assert DIDI.relocate_route_chip("不存在的路线")(ob) is None


def test_notify_push_parsing():
    """通知中心推送解析：时间标记分卡、归属特征、字段抽取（滴滴/哈啰实机措辞）。"""
    from datetime import datetime as dt

    from order_watch.notify import parse_pushes

    lines = [
        L("19:03", 0.159, 0.022, 0.019),
        # 无关卡：头条（归属不明，跳过）
        L("中共中央宣传部、中央军委国防动…", 0.40, 0.42),
        L("点击查看详情>>", 0.32, 0.445),
        L("现在", 0.89, 0.418),
        # 滴滴订单推送
        L("新订单提醒", 0.24, 0.602),
        L("独享单，距你3.7公里，20:15出发，顺路度", 0.50, 0.625),
        L("92，车费17.9元，点击查看详情", 0.40, 0.648),
        L("4分钟前", 0.855, 0.604),
        # 哈啰订单推送（图标碎片「哈啊」「花得少 坐得好」cx<0.18 应被排除）
        L("哈啰顺路订单提醒", 0.30, 0.693),
        L("发现一个顺路度75%，价格24.9元，接单", 0.44, 0.716),
        L("哈啊", 0.09, 0.715),
        L("花得少 坐得好", 0.10, 0.742),
        L("立奖2.4元的独享单，距起点4.4km，今日", 0.42, 0.739),
        L("19:15出发，从文汇苑-南门-东南…", 0.35, 0.762),
        L("6分钟前", 0.845, 0.694),
    ]
    now = dt(2026, 12, 17, 19, 3)
    pushes = parse_pushes([L(*l.args) if False else l for l in lines], now)
    by = {p["platform"]: p for p in pushes}
    assert set(by) == {"didi", "hellobike"}   # 头条卡归属不明被跳过
    d, hb_ = by["didi"], by["hellobike"]
    assert d["depart_start"] == "2026-12-17 20:15" and d["match_pct"] == 92 and d["price_yuan"] == 17.9
    assert hb_["depart_start"] == "2026-12-17 19:15" and hb_["match_pct"] == 75
    assert hb_["price_yuan"] == 24.9
    assert hb_["origin"].startswith("文汇苑-南门-东南")
    assert "花得少" not in hb_["body"] and "哈啊" not in hb_["body"]


def test_notify_banner_capture():
    """运行中顶部横幅直采：推送到达瞬间横幅就在屏幕顶端（y<0.12）。

    特征校验要拦掉 App 自己的标题栏（有归属词但无时刻/价格/顺路度）。"""
    from datetime import datetime as dt

    from order_watch.notify import parse_banner

    # 滴滴推送横幅
    lines = [
        L("19:06", 0.159, 0.022),
        L("新订单提醒", 0.24, 0.045),
        L("独享单，距你3.7公里，20:15出发，顺路度92，车费17.9元", 0.44, 0.075),
        L("顺风车", 0.30, 0.30),   # 页面标题栏（横幅区外）
    ]
    now = dt(2026, 12, 17, 19, 6)
    p = parse_banner(lines, now)
    assert p is not None and p["platform"] == "didi"
    assert p["depart_start"] == "2026-12-17 20:15" and p["match_pct"] == 92 and p["price_yuan"] == 17.9

    # App 标题栏行（无订单要素）：不能误判为横幅
    assert parse_banner([
        L("顺风车", 0.30, 0.068),
        L("市内订单", 0.16, 0.105),
    ], now) is None
