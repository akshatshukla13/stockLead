import pytest

from helpers import LAW, PATTERNS
from stocklead.filings import FilingReader, plain


@pytest.fixture
def read(config):
    reader = FilingReader(PATTERNS, config["overnight"]["routine_filings"])
    return lambda topic, text=None, fields=None, body="": reader.read(topic, body, text, fields)


def letter(subject, rest=""):
    return f"To BSE Limited, Dalal Street, Mumbai Scrip Code: 1 Subject: {subject} Dear Sir/Madam, Pursuant to {LAW}, {rest} Thanking you"


# Shortened from real filings of 24 Dec 2026.
@pytest.mark.parametrize("topic, text, event", [
    ("Updates", letter("Cyber Incident", "we wish to inform you that the Bank detected unauthorised transactions in certain customer accounts."), "cyberattack"),
    ("General Updates", letter(f"Disclosure under {LAW}", "this is to inform you that an attempt of cyber incident was detected in the Universal Application."), "cyberattack"),
    ("General Updates", letter("Resignation of Mr. A Bajaj as Chief Financial Officer"), "resignation"),
    ("Change in Management", letter("Change in Key Managerial Personnel", "Mr. A Kumar has resigned from the position of Chief Financial Officer."), "resignation"),
    ("General Updates", letter(f"Disclosure under {LAW}", "this is to inform that the Reserve Bank of India has imposed a penalty of Rs 3,74,231."), "regulator"),
    ("Action(s) taken or orders passed", letter("Receipt of GST Demand Order"), "tax_demand"),
    ("Bagging/Receiving of orders/contracts", letter("Receipt of Work Order"), "order_win"),
    ("Press Release", letter("Subsidiary Secures Domestic Service Orders", "it has been awarded two Purchase Orders from a leading client, inclusive of 18% Integrated Goods and Services Tax."), None),
])
def test_real_event_is_found_behind_a_vague_heading(read, topic, text, event):
    reading = read(topic, text)
    assert (reading.event, reading.routine) == (event, False)


def test_the_word_sebi_in_a_law_name_is_not_sebi_taking_action(read):
    reading = read("Updates", letter(f"Intimation under {LAW} (“SEBI Regulations”)", "an order dated 24 December was received by the Company from the State Tax office."))
    assert reading.event == "tax_demand"
    assert "2015" not in plain(f"Disclosure under {LAW} - Sale of land") and "Sale of land" in plain(f"Disclosure under {LAW} - Sale of land")


def test_warning_letter_about_insider_trading_is_news_but_insider_trading_forms_are_not(read):
    warning = "Ref: Regulation 30 of the SEBI (LODR) Regulations, 2015: Administrative warning letter issued by Securities and Exchange Board of India. Dear Sirs, details below"
    form = letter("Disclosure under Regulation 7(2) of SEBI (Prohibition of Insider Trading) Regulations, 2015", "we enclose Form C. SEBI order dated 1 May prescribes this form.")
    assert read("General Updates", warning).event == "regulator"
    assert (read("Updates", form).event, read("Updates", form).routine) == (None, True)


@pytest.mark.parametrize("topic, text, body", [
    ("Issue of Securities", letter("Issuance of Commercial Papers of Rs. 100 Crores"), ""),
    ("Updates", letter("Schedule of Investor Meeting"), ""),
    ("General Updates", "Dear Sir, we wish to inform you that SES has assigned an ESG RaƟng of 69.8 to the Company", ""),
    ("Price movement", None, "Significant movement in price has been observed in X Limited. The Exchange has written to the company."),
])
def test_paperwork_is_routine(read, topic, text, body):
    assert read(topic, text, body=body).routine


def test_denied_rumour_and_admitted_search(read):
    denied = read("Rumour Verification - Regulation 30(11)", letter("Clarification", "messages linked the Company with Enforcement Directorate raids on another company. All such reports are false and baseless."))
    admitted = read("Press Release", letter("Press Release", "in continuation of our intimation regarding the search conducted by the Directorate of Enforcement at the registered office of the Company. Other reports are baseless."))
    assert (denied.event, denied.denial) == ("raid", True)
    assert (admitted.event, admitted.denial) == ("raid", False)


def test_filings_sent_as_data(read):
    order = read("Bagging/Receiving of orders-XBRL", fields={"NameOfTheEntityAwardingTheOrdersOrContracts": "GFGNL", "NatureOfOrdersOrContracts": "Telecom", "AmountOfTheOrdersOrContracts": "56009949687.01"})
    assert (order.event, order.summary, round(order.amount / 1e7)) == ("order_win", "Order from GFGNL: Telecom", 5601)
    people = read("Change in Directors/KMP", fields={"NameOfDesignatedPerson": ["N One", "A Kumar"], "DesignationOfDesignatedPerson": ["Company Secretary", "Chief Financial Officer"],
                                                      "TypeOfChange": ["Appointment", "Cessation"], "CategoryOfCessation": "Resignation"})
    assert (people.event, people.summary) == ("resignation", "Resignation of Chief Financial Officer A Kumar and 1 more")
    fine = read("Actions initiated/taken-XBRL", fields={"NameOfAuthorityFromWhomActionsTakenOrOrdersPassed": "Commissioner, CGST", "AmountOfFineOrPenalty": "14000000",
                                                         "TypeOfActionsTakenOrOrdersPassed": "Imposition of fine or penalty"})
    assert (fine.event, fine.amount) == ("tax_demand", 14000000)


def test_order_value_is_read_from_the_letter_when_there_is_no_data_file(read):
    assert read("Bagging of orders", letter("Receipt of Letter of Award", "the arm has received a Letter of Award aggregating to Rs. 3673.3 Million from G R Infra.")).amount == pytest.approx(3673.3e6)
    assert read("Bagging of orders", letter("Receipt of Purchase Order")).amount is None


def test_summary_says_something_useful(read):
    assert read("Press Release", body='X Limited has informed the Exchange regarding a press release dated December 24, 2026, titled "Lupin Receives Approval in Japan".').summary == "Lupin Receives Approval in Japan"
    assert read("Updates", letter("Cyber Incident", "we wish to inform you that the Bank detected unauthorised transactions.")).summary.startswith("Cyber Incident: Bank detected")
    junk = "KSSL:REG30 December 24, 2026 To, Exchange Plaza, Bandra Kurla Complex"
    assert read("Credit Rating", junk).summary == "Credit Rating"  # an address is not a subject


def test_missing_or_odd_input_does_not_crash(read):
    for text, fields in ((None, None), ("", {}), ("x" * 50_000, {"AmountOfFineOrPenalty": "n/a"}), ("Subject:", {"NameOfDesignatedPerson": "A"})):
        assert read("Updates", text, fields).summary
