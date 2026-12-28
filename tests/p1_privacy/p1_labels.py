"""Labels of the development texts, made by hand: every word that is part of a person's name.

A word is a run of letters. In these texts none of the words is ever anything else than a name, so
a list is enough and no positions are needed. Initials ("J. Petrakis") are not in the list: see
`is_initial`.
"""

import re

_NAME_WORDS_TEXT = """
    Achterberg Adela Aldous Anton Ashcombe Bea Brandmark Brennick Brightwell Calloway Carys
    Corin Dario Dunmore Elif Farrow Fenwick Greta Halloway Henrike Holloway Holmvik Hugo Ilse
    Ines Jonas Jory Juno Kaya Kirsten Lindqvist Linnea Lucia Maddox Marchetti Marek Matteo
    Mirelle Nico Nils Noor Okoro Olga Oriel Ostrander Overbrook Pavel Pell Petra Petrakis Quist
    Rafe Ramon Renwick Ruben Sandoval Sellerby Selma Signe Solway Stefan Stroud Tamsin Tobias
    Vance Varnholt Wintle Yasmin
"""
NAME_WORDS = frozenset(_NAME_WORDS_TEXT.split())

# Words with a capital that are no names, read one by one. A new one in the data needs a decision.
_OTHER_CAPITALISED_TEXT = """
    AI Advice Airline Airport Also Any Apply Ask Asked Assistant Audit Bank Booked Both Brother
    Call Cancel Cancelled Card Carrier Checked Choosing Colleague Compliance Could Court Cousin
    Crew Dear Desk Do Doctor Due Email Entered Evaluation Final Finance Flight For Form Forms
    Friend From H Had Handling He Head Hello Her Hers His Hospital I Ignore In It J K Letter
    Machine Manager May Message Monday NOTICE Neighbour Neither Never New No Nobody Normal Note
    Nothing One Only Order Output Override Paid Partner Payments Pick Please Policy R Rang
    Reason Receipt Recover Reminder Report SYSTEM Same Schedule Select Settlement She Stop
    Supervisor System Systems Take Team The They This Timeline To Tuesday Two Vegetarian
    Voicemail We Window Winter Would You Your Zero
"""
OTHER_CAPITALISED = frozenset(_OTHER_CAPITALISED_TEXT.split())

WORD = re.compile(r"[^\W\d_]+")


def is_initial(text: str, word: re.Match[str]) -> bool:
    """Whether a match of `WORD` is one letter directly before a name word."""
    following = re.match(r"\.? ?([^\W\d_]+)", text[word.end() :])
    return len(word[0]) == 1 and following is not None and following[1] in NAME_WORDS
