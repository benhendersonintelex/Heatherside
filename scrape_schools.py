import datetime
import json
import re
import requests
from bs4 import BeautifulSoup

INFANT_URL = "https://www.heathersideinfantschool.co.uk/calendar/?calid=1&pid=6&viewid=1"
JUNIOR_URL = "https://www.heatherside-jun.hants.sch.uk/page/?title=Newsletters+and+Whole+School+Events&pid=30"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; HeathersideFamilyPlanner/1.0)"
}

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

DATE_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|"
    r"Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"(?:\s+(202\d))?\b",
    re.IGNORECASE,
)


def parse_date_iso(text: str, today: datetime.date) -> str | None:
    match = DATE_RE.search(text)
    if not match:
        return None
    day = int(match.group(1))
    month = MONTHS[match.group(2).lower()]
    if match.group(3):
        year = int(match.group(3))
    else:
        year = today.year + 1 if (month < today.month - 2) else today.year
    try:
        parsed = datetime.date(year, month, day)
        return parsed.isoformat() if parsed >= today else None
    except ValueError:
        return None


def detect_year_group(text: str) -> str:
    m = re.search(r"\b(Year\s*[R1-6]|Y[R1-6])\b", text, re.IGNORECASE)
    if not m:
        return "Whole School"
    token = re.sub(r"\s+", "", m.group(1)).upper()
    if token in ("YR", "YEARR"):
        return "Year R"
    num = token.replace("YEAR", "").replace("Y", "")
    return f"Year {num}"


def detect_action(text: str) -> tuple[str, str]:
    lower = text.lower()
    if any(w in lower for w in ("arbor", "scopay", "consent", "pay", "£", "book")):
        return "Arbor / Scopay", "Check Arbor / Scopay"
    if any(w in lower for w in ("wear", "bring", "jumper", "costume", "kit", "uniform")):
        return "Bring / Wear", "Check items to bring/wear"
    if any(w in lower for w in ("parent", "attend", "assembly", "performance", "carol", "invite")):
        return "Parent Attend", "Parent attendance"
    return "Info Only", ""


def scrape_page(url: str, school: str, label: str, today: datetime.date) -> list[dict]:
    results = []
    seen = set()
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for el in soup.select("li, p, h3, h4, a, .calendar-event, .event-title"):
            text = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if not (10 <= len(text) <= 180):
                continue
            date_iso = parse_date_iso(text, today)
            if not date_iso:
                continue
            title = text[:95] + ("..." if len(text) > 95 else "")
            key = (school, date_iso, title.lower())
            if key in seen:
                continue
            seen.add(key)
            action_type, action_text = detect_action(text)
            results.append({
                "school": school,
                "yearGroup": detect_year_group(text),
                "date": date_iso,
                "title": title,
                "actionType": action_type,
                "actionText": action_text,
                "notes": text,
                "sourceType": "newsletter",
                "newsletterLabel": label,
                "newsletterUrl": url,
            })
    except Exception as exc:
        print(f"Warning: could not scrape {school} ({exc})")
    return results


def main():
    today = datetime.date.today()
    events = []
    events.extend(scrape_page(INFANT_URL, "Infant", "Infant School Calendar", today))
    events.extend(scrape_page(JUNIOR_URL, "Junior", "Junior Newsletters & Events", today))

    payload = {
        "updatedAt": datetime.datetime.utcnow().isoformat() + "Z",
        "events": events,
    }
    with open("events.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"Wrote {len(events)} upcoming events to events.json")


if __name__ == "__main__":
    main()
