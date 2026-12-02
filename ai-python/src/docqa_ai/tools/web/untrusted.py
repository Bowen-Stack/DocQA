from __future__ import annotations

import re

_TAG_ESCAPE = re.compile(r"<\s*(/?)\s*untrusted", re.IGNORECASE)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# 精确删除除 \n \t 外的 C0/C1 控制字符；translate 避免正则范围被误读为过滤白名单。
_CONTROL = dict.fromkeys((*range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20), *range(0x7F, 0xA0)))


def _neutralize(text: str) -> str:
    """Third-party text must not be able to close the wrapper and escape as instructions."""

    cleaned = _ANSI.sub("", text).translate(_CONTROL)
    return _TAG_ESCAPE.sub(lambda match: f"&lt;{match.group(1)}untrusted", cleaned)


def wrap_untrusted(source: str, body: str) -> str:
    return f'<untrusted source="{source}">\n{_neutralize(body).strip()}\n</untrusted>'
