"""What to do about a piece of news, in plain words. Simple rules, no AI and no live price.

"buy" only marks a candidate for a paper trade. Nothing here places an order.
"""

from datetime import date, datetime, timedelta

from stocklead.market import Calendar

BUY, LATER, WAIT, SKIP = "buy", "later", "wait", "skip"


def decide(section: str, event: str | None, standing: str | None, moved: str | None, amount: float | None, large: bool, order_floor: float, paperwork: bool = False) -> tuple[str, str] | None:
    """The action and its reason. Bad news is never a buy; good news is one only when it is filed, sizeable and not in the price yet."""
    if section in ("warnings", "bad"):
        return LATER, "Bad news about the company."
    if section != "good":
        return None
    if event == "upgrade":
        return SKIP, "This is a broker's opinion, not company news."
    if paperwork:
        return SKIP, "Paperwork for news that was already out."
    if moved:
        return SKIP, "The price already rose on this." if moved == "rose" else "The price fell despite this."
    if standing != "confirmed":
        return WAIT, "No company filing seen yet."
    if event == "order_win":
        if amount is None:
            return WAIT, "Order value not found. Check the filing."
        if amount < order_floor:
            return SKIP, f"The order is under ₹{order_floor / 1e7:,.0f} crore."
    elif not large:
        return SKIP, "The company is outside the Nifty 500."
    return BUY, "Confirmed by a company filing, and no price move reported yet."


def words(action: dict | None) -> str:
    """The action as a short instruction, for alerts."""
    if not action:
        return "Read this"
    if action["do"] == BUY:
        return {"open": "Potential buy at market open", "now": "Potential buy now", "passed": "Too late to buy now"}[action["when"]]
    return {LATER: "Don't buy now, buy later", WAIT: "Wait", SKIP: "Skip"}[action["do"]]


def timing(at: datetime, now: datetime, calendar: Calendar, minutes: int) -> tuple[str, datetime]:
    """When news from `at` can first be acted on: "open" (at the coming open), "now", or "passed"."""
    first = at if calendar.in_session(at) else calendar.next_open(at)
    if now < first:
        return "open", first
    return ("now" if calendar.in_session(now) and now - first <= timedelta(minutes=minutes) else "passed"), first


def look_again(at: datetime, calendar: Calendar, days: int) -> date:
    """The open that comes `days` trading days after the first open that followed the news."""
    when = calendar.next_open(at)
    for _ in range(days):
        when = calendar.next_open(when)
    return when.date()
