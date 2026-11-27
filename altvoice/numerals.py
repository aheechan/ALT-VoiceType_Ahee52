"""Deterministic Chinese-number normalization for ASR output.

ASR models frequently emit Chinese numerals ("二零二五", "三千五百").
Prompts alone are not reliable, especially when the correction model is
unavailable or conservatively preserves the source.  This module converts the
high-confidence number patterns that appear in dictation, while leaving idioms
such as 一起 / 一直 / 十分重要 untouched.

Counted nouns use uppercase financial Chinese numerals ("壹个", "贰个"), while
plain numbers and continuous digit strings use Arabic digits ("37", "1080").
"""

from __future__ import annotations

import re

_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_DIGIT_CHARS = "零〇一二三四五六七八九两"
_UNITS = {"十": 10, "百": 100, "千": 1000}
_BIG_UNITS = {"万": 10_000, "亿": 100_000_000}
_CHINESE_NUMBER = rf"[负]?[{_DIGIT_CHARS}十百千万亿]+(?:点[{_DIGIT_CHARS}]+)?"

_UPPER_DIGITS = "零壹贰叁肆伍陆柒捌玖"
_UPPER_UNITS = ("仟", "佰", "拾", "")
_COUNT_MEASURES = (
    "个|只|条|件|张|本|台|套|位|人|次|遍|倍|层|楼|页|"
    "辆|架|艘|间|家|所|份|瓶|杯|碗|颗|粒|根|支|把|双|对|群|堆"
)

# Chinese number + measure: counted nouns keep Chinese characters.
_COUNT_CN = re.compile(rf"({_CHINESE_NUMBER})({_COUNT_MEASURES})")
_COUNT_AR = re.compile(rf"(?<!\d)(\d+)({_COUNT_MEASURES})")


def _parse_integer(token: str) -> str:
    token = token.lstrip("负")
    if not any(ch in token for ch in "十百千万亿"):
        # A pure digit string: keep leading zeroes (years, phone numbers).
        return "".join(str(_DIGITS[ch]) for ch in token if ch in _DIGITS)
    total = 0
    section = 0
    number = 0
    for char in token:
        if char in _DIGITS:
            number = _DIGITS[char]
        elif char in _UNITS:
            if number == 0:
                number = 1
            section += number * _UNITS[char]
            number = 0
        elif char in _BIG_UNITS:
            section += number
            number = 0
            if char == "万":
                total += section * 10_000
            else:
                total = (total + section) * 100_000_000
            section = 0
    return str(total + section + number)


def _parse_number(token: str) -> str:
    negative = token.startswith("负")
    token = token.lstrip("负")
    if "点" in token:
        whole, fraction = token.split("点", 1)
        whole_value = _parse_integer(whole) if whole else "0"
        fraction_value = "".join(
            str(_DIGITS[ch]) for ch in fraction if ch in _DIGITS
        )
        value = f"{whole_value}.{fraction_value or '0'}"
    else:
        value = _parse_integer(token)
    return f"-{value}" if negative else value


def _four_digit_upper(value: int) -> str:
    out = ""
    zero_pending = False
    for divisor, unit in zip((1000, 100, 10, 1), _UPPER_UNITS):
        digit, value = divmod(value, divisor)
        if digit:
            if zero_pending and out:
                out += "零"
            out += _UPPER_DIGITS[digit] + unit
            zero_pending = False
        elif out and value:
            zero_pending = True
    return out


def _upper_integer(value: int) -> str:
    if value == 0:
        return "零"
    if value < 10_000:
        return _four_digit_upper(value)
    if value < 100_000_000:
        high, low = divmod(value, 10_000)
        out = _four_digit_upper(high) + "万"
        if low:
            if low < 1000:
                out += "零"
            out += _four_digit_upper(low)
        return out
    high, low = divmod(value, 100_000_000)
    out = _upper_integer(high) + "亿"
    if low:
        if low < 10_000_000:
            out += "零"
        out += _upper_integer(low)
    return out


def _upper_number(token: str) -> str:
    negative = token.startswith("负")
    token = token.lstrip("负")
    if "点" in token:
        whole, fraction = token.split("点", 1)
        result = _upper_integer(int(_parse_integer(whole or "零"))) + "点"
        result += "".join(_UPPER_DIGITS[_DIGITS[ch]] for ch in fraction if ch in _DIGITS)
    else:
        result = _upper_integer(int(_parse_integer(token)))
    return f"负{result}" if negative else result


def _replace_percent(match: re.Match[str]) -> str:
    return f"{_parse_number(match.group(1))}%"


def _replace_number(match: re.Match[str]) -> str:
    return _parse_number(match.group(1))


def _replace_count_cn(match: re.Match[str]) -> str:
    return f"{_upper_number(match.group(1))}{match.group(2)}"


def _replace_count_ar(match: re.Match[str]) -> str:
    return f"{_upper_integer(int(match.group(1)))}{match.group(2)}"


def _replace_standalone(match: re.Match[str]) -> str:
    token = match.group(1)
    core = token.lstrip("负")
    # One-character numerals are too often idioms (一起, 一直, 十分).
    if len(core) == 1:
        return token
    if len(core) == 2 and core[-1] not in "十百千万亿":
        return token
    # "千万" is often an adverb, not a number.
    if core in {"千万", "万万"}:
        return token
    return _parse_number(token)


def normalize_numbers(text: str) -> str:
    """Convert high-confidence Chinese number phrases to numerals."""
    if not text:
        return text
    result = text

    # Percentages first, so "百分之三十" does not become "百分之30".
    result = re.sub(rf"百分之({_CHINESE_NUMBER})", _replace_percent, result)

    # Four-digit year: 二零二五 -> 2025.
    result = re.sub(
        rf"([零〇一二三四五六七八九]{{4}})年",
        lambda m: f"{_parse_number(m.group(1))}年",
        result,
    )

    # Month / day: 十一月七日 -> 11月7日.
    result = re.sub(
        rf"({_CHINESE_NUMBER})月({_CHINESE_NUMBER})([日号])",
        lambda m: f"{_parse_number(m.group(1))}月{_parse_number(m.group(2))}{m.group(3)}",
        result,
    )

    # Counted nouns keep uppercase financial Chinese: 一个 -> 壹个, 25个 -> 贰拾伍个.
    result = _COUNT_CN.sub(_replace_count_cn, result)
    result = _COUNT_AR.sub(_replace_count_ar, result)

    # Phone-like long digit sequences: 一三八... -> 138...
    result = re.sub(
        rf"(?<![零〇一二三四五六七八九两])([零〇一二三四五六七八九]{{7,}})(?![零〇一二三四五六七八九两])",
        lambda m: _parse_integer(m.group(1)),
        result,
    )

    # General numbers with ordinary units (currency, time, measurement).
    units = "块|元|岁|天|年|小时|分钟|秒|米|公里|公斤|斤|克|升|毫升|度|角|毛"
    result = re.sub(
        rf"({_CHINESE_NUMBER})({units})",
        lambda m: f"{_parse_number(m.group(1))}{m.group(2)}",
        result,
    )

    # Continuous spoken digits: 三七零 -> 370, 一零八零 -> 1080.
    # Also convert multi-character numbers without a measure word:
    # 三十七 -> 37, 一千三百五十二 -> 1352.
    result = re.sub(
        rf"(?<![{_DIGIT_CHARS}十百千万亿])({_CHINESE_NUMBER})(?![{_DIGIT_CHARS}十百千万亿])",
        _replace_standalone,
        result,
    )

    return result
