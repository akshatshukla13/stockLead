from datetime import timedelta

import pytest

from helpers import PATTERNS, filing, ist, setup_names, story
from stocklead.models import to_text
from stocklead.review import Reviewer, alike, significant_words

START, END, NOW = ist(24, 15, 30), ist(28, 9, 15), ist(24, 21)
CYBER = "Subject: Cyber Incident Dear Sir, we wish to inform you that the Bank detected unauthorised transactions."


@pytest.fixture
def review(db, config):
    setup_names(db)
    db.log_poll("nse", ist(24, 20, 59), True, 200, 0, 0, 1)

    def run(shares=(), now=NOW):
        content = Reviewer(db, config, PATTERNS).overnight(START, END, now, set(shares))
        return {name: {e["symbol"] or e["name"]: e for e in entries} for name, entries in content["sections"].items()}, content

    return run


def test_filing_and_news_about_one_event_become_one_warning(db, config, review):
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), text=CYBER)
    story(db, config, "CSB Bank flags cyberattack after suspicious transactions - Mint", ist(24, 18, 25))
    story(db, config, "CSB Bank flags cyberattack after suspicious transactions - ET", ist(24, 18, 40), source="economic_times")
    sections, content = review()
    entry = sections["warnings"]["CSBBANK"]
    assert entry["action"]["do"] == "later" and len(entry["developments"]) == 1
    news = entry["developments"][0]
    assert news["title"] == "CSB Bank flags cyberattack after suspicious transactions"
    assert news["standing"]["label"] == "confirmed" and news["standing"]["link"].endswith(".pdf")
    assert len(news["reports"]) == 2 and "Too few cases" in news["history"]
    assert [(a["symbol"], a["news_minutes"]) for a in content["ahead"]] == [("CSBBANK", 53)]


def test_owned_share_says_check_it_instead(db, config, review):
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), text=CYBER)
    entry = review(shares=["CSBBANK"])[0]["warnings"]["CSBBANK"]
    assert (entry["action"]["do"], entry["owned"]) == ("later", ["CSBBANK"])


def test_bad_news_is_never_listed_as_good(db, config, review):
    story(db, config, "AGI Infra shares crash after ED raid", ist(24, 16))
    story(db, config, "AGI Infra bags order worth Rs 500 crore", ist(24, 17))
    sections, _ = review()
    assert list(sections["warnings"]) == ["AGIIL"] and not sections["good"]
    assert {d["section"] for d in sections["warnings"]["AGIIL"]["developments"]} == {"warnings", "good"}


def test_rumour_denied_and_confirmed(db, config, review):
    story(db, config, "AGI Infra shares crash after ED raid", ist(24, 16))
    story(db, config, "Motisons Jewellers shares sink on ED raid buzz", ist(24, 16))
    standing = lambda s: review()[0]["warnings"][s]["developments"][0]["standing"]["label"]  # noqa: E731
    assert (standing("AGIIL"), standing("MOTISONS")) == ("rumour", "rumour")
    # Filed the day before the story, so outside the list but still proof.
    filing(db, config, "AGIIL", "Press Release", ist(23, 17), text="Subject: Search Dear Sir, a search was conducted by the Directorate of Enforcement at the registered office of the Company.")
    filing(db, config, "MOTISONS", "Rumour Verification - Regulation 30(11)", ist(24, 8, 50), text="Subject: Clarification Dear Sir, reports linking the Company with Enforcement Directorate raids are false and baseless.")
    assert (standing("AGIIL"), standing("MOTISONS")) == ("confirmed", "denied")


def test_another_companys_denial_is_not_the_headline(db, config, review):
    story(db, config, "Jewellery stock cracks 42% amid ED raid on AGI Infra; company denies association", ist(24, 16))
    filing(db, config, "AGIIL", "Press Release", ist(24, 17), text="Subject: Search at our office Dear Sir, a search was conducted by the Directorate of Enforcement at the registered office of the Company.")
    news = review()[0]["warnings"]["AGIIL"]["developments"][0]
    assert news["standing"]["label"] == "confirmed" and "denies" not in news["title"] and len(news["reports"]) == 2


def test_headline_denial_without_a_filing(db, config, review):
    story(db, config, "Motisons Jewellers denies ED raid", ist(24, 16))
    standing = review()[0]["warnings"]["MOTISONS"]["developments"][0]["standing"]
    assert standing["label"] == "denied" and "not seen its filing" in standing["note"]


def test_customer_and_quoted_expert_are_not_the_subject(db, config, review):
    story(db, config, "Pace Digitek bags Rs 367 crore order for NTPC project", ist(24, 16))
    story(db, config, "CSB Bank cyberattack exposes risks beyond data theft: Infosys", ist(24, 16))
    sections, _ = review()
    assert list(sections["good"]) == ["PACEDIGITK"] and list(sections["warnings"]) == ["CSBBANK"]
    assert sections["good"]["PACEDIGITK"]["amount"] == 367e7


def test_a_tax_order_is_never_an_order_win(db, config, review):
    filing(db, config, "NTPC", "General Updates", ist(24, 16), text="Subject: Receipt of GST order Dear Sir, this is to inform you that the Company has received an Order on December 24, 2026 from the State Tax Officer.")
    filing(db, config, "KEC", "Press Release", ist(24, 16), text="Subject: Receipt of favourable order from Income Tax Tribunal Dear Sir, details below.")
    sections, content = review()
    assert not sections["good"] and content["ahead"] == []
    assert sections["other"]["NTPC"]["developments"][0]["event"] == "tax_demand"


def test_price_move_is_about_the_share_not_the_market(db, config, review):
    story(db, config, "Infosys shares jump 5% even as market falls", ist(24, 16))
    story(db, config, "KEC International shares slump while Nifty rises", ist(24, 16))
    other = review()[0]["other"]
    assert [other[s]["developments"][0]["moved"] for s in ("INFY", "KEC")] == ["rose", "fell"]


def test_bare_resignation_heading_joins_the_filing_that_names_the_person(db, config, review):
    filing(db, config, "KEC", "Change in Management", ist(24, 16), text="Subject: Resignation of Mr A Kumar as Chief Financial Officer Dear Sir, details below.")
    filing(db, config, "KEC", "Resignation of Director/KMP/SMP", ist(24, 16, 5), status="unsupported")
    assert len(review()[0]["warnings"]["KEC"]["developments"]) == 1


def test_noise_is_left_out(db, config, review):
    filing(db, config, "INFY", "Updates", ist(24, 16), text="Subject: Schedule of Investor Meeting Dear Sir, details below.")
    story(db, config, "Infosys share price target raised to Rs 2,000 by broker", ist(24, 16))
    story(db, config, "Stocks to watch: Infosys, NTPC, KEC, Adani Power, UltraTech Cement", ist(24, 16))
    story(db, config, "Infosys raid on old rivals", ist(24, 15, 29))  # before the close, so on yesterday's list
    sections, content = review()
    assert not any(sections.values()) and content["counts"]["collected"] == {"filing": 1, "news": 2}


def test_small_tax_orders_do_not_crowd_the_bad_news(db, config, review):
    fields = {"NameOfAuthorityFromWhomActionsTakenOrOrdersPassed": "Commissioner, CGST", "TypeOfActionsTakenOrOrdersPassed": "penalty", "AmountOfFineOrPenalty": "14000000"}
    filing(db, config, "ULTRACEMCO", "Actions taken or orders passed-XBRL", ist(24, 16), fields=fields)
    filing(db, config, "NTPC", "Actions taken or orders passed-XBRL", ist(24, 16), fields={**fields, "AmountOfFineOrPenalty": "2000000000"})
    sections, _ = review()
    assert list(sections["other"]) == ["ULTRACEMCO"] and list(sections["bad"]) == ["NTPC"]


def test_group_news_is_kept_and_matches_owned_members(db, config, review):
    story(db, config, "Short seller targets Adani, alleges fraud", ist(24, 16))
    entry = review(shares=["ADANIPOWER"])[0]["warnings"]["Adani group"]
    assert entry["owned"] == ["ADANIPOWER"] and entry["action"]["do"] == "later"


def test_filing_already_in_the_news_is_not_called_ahead(db, config, review):
    story(db, config, "CSB Bank hit by cyberattack", ist(24, 17))
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), text=CYBER)
    assert review()[1]["ahead"] == []


def test_missing_days_are_admitted(db, config, review):
    texts = review(now=ist(28, 8, 40))[1]["missing"]
    assert texts[0].startswith("Filings made after 8:59 pm on Thu 24 Dec") and [t[:29] for t in texts[1:]] == ["No filings were collected on " for _ in range(4)]
    for day in (24, 25, 26, 27):
        db.log_poll("nse", ist(day, 23, 58), True, 200, 0, 0, 1)
    db.log_poll("nse", ist(28, 8, 39), True, 200, 0, 0, 1)
    assert review(now=ist(28, 8, 40))[1]["missing"] == []


def test_a_document_read_later_updates_the_list(db, config):
    setup_names(db)
    item = filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), status="pending")
    reviewer = Reviewer(db, config, PATTERNS)
    assert reviewer.views(START, NOW)[0].event is None and reviewer.views(START, NOW)[0].waiting
    db.finish_document(item, "done", text=CYBER)
    assert reviewer.views(START, NOW)[0].event == "cyberattack"


def test_similar_headlines():
    words = lambda t: significant_words(t, "Bharat Electronics Limited")  # noqa: E731
    assert alike(words("Bharat Electronics bags second order worth ₹1,035 crore"), words("BEL in focus after orders worth Rs 1,035 crore"))
    assert not alike(words("Bharat Electronics opens plant in 2026"), words("Q2 profit rises in 2026"))
    assert not alike(words(""), words("Bharat Electronics"))


def test_everything_is_plain_data(review, db, config):
    filing(db, config, "CSBBANK", "Updates", ist(24, 17, 32), text=CYBER)
    import json
    content = review()[1]
    assert json.loads(json.dumps(content)) == content and content["from"] == to_text(START) and content["made_at"] == to_text(NOW)
    assert content["ready_at"] == to_text(END - timedelta(minutes=45))
