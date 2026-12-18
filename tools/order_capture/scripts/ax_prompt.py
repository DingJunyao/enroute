"""触发「辅助功能」授权弹窗：运行后 macOS 会弹「<宿主 App> 想要控制此电脑」。

点「打开系统设置」即跳到正确的权限面板；若已授权则什么也不弹。
"""

from ApplicationServices import AXIsProcessTrustedWithOptions
from CoreFoundation import (
    CFDictionaryCreateMutable,
    CFDictionarySetValue,
    CFStringCreateWithCString,
    kCFBooleanTrue,
    kCFStringEncodingUTF8,
)

key = CFStringCreateWithCString(None, b"AXTrustedCheckOptionPrompt", kCFStringEncodingUTF8)
opts = CFDictionaryCreateMutable(None, 0, None, None)
CFDictionarySetValue(opts, key, kCFBooleanTrue)

if AXIsProcessTrustedWithOptions(opts):
    print("已拥有辅助功能权限，无需授权。")
else:
    print("已触发授权弹窗：屏幕上应出现「<宿主 App> 想要控制此电脑」，点「打开系统设置」并开启 Qoder CN。")
