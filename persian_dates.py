"""Keep dates in Persian news correct through machine translation.

The translator takes Iranian months for other months ("6 Dey" became "6 December")
and gives several Gregorian months wrong Kurdish names. So it never sees a month:
each date is calculated here and sent as a mark such as "[27/12]", which it leaves
alone, and the mark becomes "27ی کانوونی یەکەم" in the finished translation.
"""
from datetime import date, datetime, timezone
import re

KURDISH = ("کانوونی دووەم", "شوبات", "ئازار", "نیسان", "ئایار", "حوزەیران", "تەممووز", "ئاب", "ئەیلوول",
           "تشرینی یەکەم", "تشرینی دووەم", "کانوونی یەکەم")
KURDISH_SOLAR = ("خاکەلێوە", "گوڵان", "جۆزەردان", "پووشپەڕ", "گەلاوێژ", "خەرمانان", "ڕەزبەر", "گەڵاڕێزان",
                 "سەرماوەز", "بەفرانبار", "ڕێبەندان", "ڕەشەممە")
SOLAR = ("فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند")
GREGORIAN = ("ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن", "ژوئیه", "اوت", "سپتامبر", "اکتبر", "نوامبر", "دسامبر")
MONTHS = {name: ("solar", number) for number, name in enumerate(SOLAR, 1)}
MONTHS.update({name: ("gregorian", number) for number, name in enumerate(GREGORIAN, 1)})
MONTHS.update({"ژوییه": ("gregorian", 7), "جولای": ("gregorian", 7), "آگوست": ("gregorian", 8)})
# These are also ordinary words (arrow or bullet, fog, out), so they need more than a number beside them.
WEAK = {"تیر"}
NEVER_ALONE = {"مه", "اوت"}

FIRST_TWENTY = ("یکم دوم سوم چهارم پنجم ششم هفتم هشتم نهم دهم یازدهم دوازدهم سیزدهم چهاردهم پانزدهم شانزدهم هفدهم "
                "هجدهم نوزدهم بیستم").split()
UNITS = FIRST_TWENTY[:9]
# Spelled without spaces, as _day() reads them.
ORDINALS = {word: number for number, word in enumerate(FIRST_TWENTY, 1)}
ORDINALS.update({"بیستو" + word: 20 + number for number, word in enumerate(UNITS, 1)})
ORDINALS.update({"اول": 1, "سیام": 30, "سیویکم": 31})

S = r"[\s\u200c]"
D = r"[0-9۰-۹]"
DAY = (rf"(?:(?<![0-9۰-۹./:\-])[0-3۰-۳]?{D}(?!{D})(?:{S}?(?:ام|اُم|م)(?!\w))?"
       rf"|(?<!\w)(?:(?:بیست|سی){S}*و{S}*(?:{'|'.join(UNITS)})|سی{S}?ام|اول|{'|'.join(FIRST_TWENTY)})(?!\w))")
MONTH = "(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + ")"
SOLAR_MONTH = "(?:" + "|".join(sorted(SOLAR, key=len, reverse=True)) + ")"
JOIN = r"\s*(?:\s(?:و|تا|به|الی|یا)\s|[-–،])\s*"
YEAR = rf"(?:[1۱][34۳۴]|[1۱][9۹]|[2۲][0۰]){D}{{2}}(?!{D})"
MONTH_END = rf"(?P<mah>{S}?ماه)?(?!\u200c?\w)(?:\s*(?:سال\s+)?(?P<year>{YEAR}))?"

DATE = re.compile(rf"(?P<days>{DAY}(?:{JOIN}{DAY})*)(?:{S}*|\s+ماه\s+)(?P<month>{MONTH})" + MONTH_END)
NUMERIC = re.compile(rf"(?<![0-9۰-۹/\-])(?P<y>[1۱](?:[3۳]{D}|[4۴][01۰۱]){D})(?P<sep>[/\-])(?P<m>{D}{{1,2}})(?P=sep)"
                     rf"(?P<d>{D}{{1,2}})(?![0-9۰-۹/\-])")
ALONE = re.compile(rf"(?<![\w\u200c])(?P<month>{MONTH})" + MONTH_END)
PERSIAN = re.compile(r"[۰-۹گپچژیک]")
DAY_CONTEXT = re.compile(rf"(?:روز|مورخ|تاریخ|شنبه|جمعه)[\s،\u200c(]*$")
MONTH_CONTEXT = re.compile(
    rf"(?<!\w)(?:پایان|ابتدای|آغاز|اوایل|اواسط|اواخر|انتهای|نیمه|نیمهٔ|نیمه‌ی|ماه|(?:هفته|نیمه|دهه){S}+"
    rf"(?:اول|نخست|دوم|سوم|چهارم|آخر|پایانی))\s+$")
PART_OF_MONTH = re.compile(r"(?:هفته|نیمه|دهه|مرحله|دور|فاز)(?:[ٔ]|\u200cی)?\s+$")
PAIR = re.compile(r"\s*(?:[(（]\s*(?:برابر با|مصادف با|معادل)?|[،,]?\s*(?:و|برابر با|مصادف با|معادل)\s|[،,/]|[-–])\s*")


def _number(text):
    return int(text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")))


def _day(text):
    digits = re.match(D + "+", text)
    return _number(digits.group()) if digits else ORDINALS.get(re.sub(S, "", text), 0)


def _ordinal(year, month, day):
    year += 1595
    days = 365 * year + year // 33 * 8 + (year % 33 + 3) // 4
    return days + (31 * (month - 1) if month < 7 else 30 * (month - 7) + 186) + day


_OFFSET = date(2026, 3, 21).toordinal() - _ordinal(1405, 1, 1)


def to_gregorian(year, month, day):
    """The Gregorian date of an Iranian date, or None when there is no such day."""
    if not 1 <= month <= 12 or not 1 <= day <= (31 if month < 7 else 30):
        return None
    ordinal = _ordinal(year, month, day)
    if month == 12 and ordinal >= _ordinal(year + 1, 1, 1):
        return None
    return date.fromordinal(ordinal + _OFFSET)


def _near(month, day, today):
    """The Iranian date without a year that is closest to today."""
    dates = [found for year in range(today.year - 623, today.year - 619)
             if (found := to_gregorian(year, month, day))]
    return min(dates, key=lambda found: abs((found - today).days), default=None)


class _Found:
    """One written date: its place in the text, and the day, month and perhaps year it means."""

    def __init__(self, start, end, calendar, month, day, year, today):
        self.start, self.end, self.calendar, self.month, self.day = start, end, calendar, month, day
        self.year, self.solar = year, None
        if calendar == "solar":
            self.solar = (month, day)
            self.settle(to_gregorian(year, month, day) if year else _near(month, day, today))
        else:
            try:
                date(year or 2024, month, day)
            except ValueError:
                self.month = None

    def settle(self, found):
        self.month, self.day = (found.month, found.day) if found else (None, None)
        self.year = found.year if found and self.year else None

    @property
    def text(self):
        return f"{self.day}ی {KURDISH[self.month - 1]}" + (f"ی {self.year}" if self.year else "")

    @property
    def mark(self):
        return f"{self.day}/{self.month}"


class _Month:
    def __init__(self, start, end, calendar, month, year):
        self.start, self.end = start, end
        self.text = (KURDISH_SOLAR if calendar == "solar" else KURDISH)[month - 1]
        if year:
            self.text += f"ی {year}" + ("ی هەتاوی" if calendar == "solar" else "")
        self.mark = None


def _year_fits(calendar, year):
    return year is None or (year < 1500) == (calendar == "solar")


def _dates(text, today):
    for match in NUMERIC.finditer(text):
        found = _Found(match.start(), match.end(), "solar", _number(match["m"]), _number(match["d"]),
                       _number(match["y"]), today)
        if found.month:
            yield found
    for match in DATE.finditer(text):
        name, before = match["month"], text[:match.start()]
        calendar, month = MONTHS[name]
        year = _number(match["year"]) if match["year"] else None
        end = match.end()
        if not _year_fits(calendar, year):
            year, end = None, match.start("year")
            end = match.start() + len(text[match.start():end].rstrip())
        days = [(match.start("days") + part.start(), match.start("days") + part.end(), _day(part.group()))
                for part in re.finditer(DAY, match["days"])]
        if PART_OF_MONTH.search(before) and len(days) == 1:
            continue
        if name in WEAK and not (match["mah"] or year or len(days) > 1 or DAY_CONTEXT.search(before)):
            continue
        # "29 to 2 Bahman" does not say which month the 29th is in.
        first = len(days) - 1
        while first and days[first - 1][2] < days[first][2]:
            first -= 1
        found = [_Found(start, stop, calendar, month, day, year, today) for start, stop, day in days[first:]]
        found[-1].end = end
        if all(one.month for one in found):
            yield from found


def _months(text, taken):
    for match in ALONE.finditer(text):
        name = match["month"]
        calendar, month = MONTHS[name]
        year = _number(match["year"]) if match["year"] else None
        end = match.end()
        if not _year_fits(calendar, year):
            year, end = None, match.end("mah") if match["mah"] else match.end("month")
        if any(match.start() < one.end and one.start < end for one in taken):
            continue
        before, after = text[:match.start()], text[end:]
        clear = match["mah"] or year or MONTH_CONTEXT.search(before)
        if calendar == "gregorian":
            clear = clear or name not in NEVER_ALONE
        else:
            clear = (clear or re.match(rf"\s+(?:و|تا|یا)\s+{SOLAR_MONTH}(?!\u200c?\w)", after)
                     or re.search(rf"(?<!\w){SOLAR_MONTH}\s+(?:و|تا|یا)\s+$", before)
                     or name == "دی" and re.search(r"(?<!\w)(?:در|اعتراضات|خیزش|قیام)\s+$", before))
        if clear:
            yield _Month(match.start(), end, calendar, month, year)


def _without_repeats(text, dates):
    """ "26 December (5 Dey)" is one day written in two calendars: keep it once."""
    kept = []
    for one in dates:
        # The dates just before, in the same list: "8 and 9 January (18 and 19 Dey)".
        repeated = None
        for other in kept[-3:]:
            if other.calendar == one.calendar:
                continue
            if one.solar and other.year and not one.year:
                one.settle(_near(*one.solar, date(other.year, other.month, other.day)))
            if other.solar and one.year and not other.year:
                other.settle(_near(*other.solar, date(one.year, one.month, one.day)))
            if (other.month, other.day) == (one.month, one.day) and (
                    not other.year or not one.year or other.year == one.year):
                repeated = other
        previous = kept[-1] if kept else None
        gap = text[previous.end:one.start] if previous else ""
        if repeated is None or not (PAIR.fullmatch(gap) or re.fullmatch(JOIN, gap)):
            kept.append(one)
            continue
        repeated.year = repeated.year or one.year
        previous.end = one.end
        if re.search(r"[(（]", gap):
            previous.open = True
        if getattr(previous, "open", False):
            closing = re.match(r"\s*[)）]", text[one.end:])
            if closing:
                previous.end += closing.end()
                previous.open = False
    return kept


def find(text, now=None):
    """Every date and month of a Persian text, in order."""
    if not PERSIAN.search(text):
        return []
    today = (now or datetime.now(timezone.utc)).date()
    dates = _without_repeats(text, sorted(_dates(text, today), key=lambda one: one.start))
    return sorted(dates + list(_months(text, dates)), key=lambda one: one.start)


def _replace(text, found, words):
    parts, position = [], 0
    for one, word in zip(found, words):
        parts += [text[position:one.start], word]
        position = one.end
    return "".join(parts) + text[position:]


def protect(text, now=None):
    """The text with marks for its dates, and the (mark, Kurdish words) pairs to put back."""
    found = find(text, now)
    marks, words = {}, []
    for one in found:
        if one.text not in marks:
            mark = one.mark or f"M{10 + sum(value.startswith('M') for value in marks.values())}"
            # The translator may turn "27/12" into "12/27", so 4/5 and 5/4 cannot stand in one text.
            used = {frozenset(value.split("/")) for value in marks.values()}
            spare = (f"{day}/{month}" for month in range(12, 0, -1) for day in range(13, 32))
            while frozenset(mark.split("/")) in used:
                mark = next(spare)
            marks[one.text] = mark
        words.append(f"[{marks[one.text]}]")
    return _replace(text, found, words), [(mark, kurdish) for kurdish, mark in marks.items()]


def plain(text, now=None):
    """The text with dates as plain numbers, for when the translator dropped a mark."""
    today = (now or datetime.now(timezone.utc)).date()
    found = find(text, now)
    return _replace(text, found, [
        f"{one.day}/{one.month}/{one.year or _year(one, today)}" if one.mark else one.text for one in found])


def _year(one, today):
    if one.solar:
        return _near(*one.solar, today).year
    # Whole months are enough to tell which year is nearest.
    return min(range(today.year - 1, today.year + 2),
               key=lambda year: abs((year - today.year) * 12 + one.month - today.month))


def restore(translated, marks):
    """Put the dates back, or return None when the translator lost one of them."""
    translated = str(translated or "")
    values = {}
    for mark, kurdish in marks:
        values[frozenset([mark] if mark[0] == "M" else map(int, mark.split("/")))] = kurdish
    seen = set()

    def back(match):
        key = (frozenset([f"M{int(match[1])}"]) if match[1] else frozenset((int(match[2]), int(match[3]))))
        if key not in values:
            return match.group()
        seen.add(key)
        return values[key]

    translated = re.sub(r"\[\s*(?:[Mm]\s*(\d+)|(\d+)\s*/\s*(\d+))\s*\]", back, translated)
    return translated if len(seen) == len(values) else None
