"""D-2, D-4 and D-5: which words are names, and which names are one person."""

# ruff: noqa: RUF001 - wide, Greek and curly characters are what these tests are about

import pytest
from p1_support import (
    NOBODY,
    SHOWN_ORDER,
    Script,
    cleaned,
    make_case,
    reduced_text,
    reduced_texts,
    texts_of,
)

from recon.privacy import reduce_case

_LIST = """
    airline carrier airport system bank receipt card flight ticket window aisle desk team manager
    supervisor assistant doctor brother sister mother father wife husband son daughter cousin friend
    colleague neighbour neighbor partner twin roommate companion customer passenger client agent
    refund refunds payment payments settlement booking reservation chargeback fee fare form note
    first second third one two three zero hers his mr mrs ms miss dr sir madam person email phone
    iban placeholder notice advice audit finance compliance evaluation timeline voicemail i ai
    monday tuesday wednesday thursday friday saturday sunday january february march april may june
    july august september october november december
"""
FIXED_LIST = _LIST.split()


# Numbers and links


def test_people_are_numbered_over_the_notes_and_then_the_records_as_shown() -> None:
    names = "Anna Boris Clara David Elena Felix Gerda Heiko Irene Jakob Katja"
    people = names.split()
    references = {i: f"Sent by {p}." for i, p in zip(SHOWN_ORDER, people, strict=True)}
    case = make_case("Lotte rang.", "Then Moritz did.", references=references)
    result = reduce_case(case, Script(" ".join([*people, "Lotte", "Moritz"])))

    texts = texts_of(result.case)
    assert [n.text for n in result.case.notes] == ["PERSON_1 rang.", "Then PERSON_2 did."]
    assert [texts[i] for i in SHOWN_ORDER] == [f"Sent by PERSON_{n}." for n in range(3, 14)]
    assert result.names == {
        f"PERSON_{n}": name for n, name in enumerate(["Lotte", "Moritz", *people], 1)
    }


def test_a_full_name_is_one_placeholder_and_keeps_its_number() -> None:
    texts, names = reduced_texts(
        Script("Anton Sellerby Kirsten Aldous"),
        "Anton Sellerby met Kirsten Aldous.",
        "Kirsten Aldous paid Anton Sellerby.",
    )
    assert texts == ["PERSON_1 met PERSON_2.", "PERSON_2 paid PERSON_1."]
    assert names == {"PERSON_1": "Anton Sellerby", "PERSON_2": "Kirsten Aldous"}


@pytest.mark.parametrize("short", ["Jonas", "Petrakis", "J. Petrakis", "J Petrakis", "PETRAKIS"])
@pytest.mark.parametrize("short_first", [True, False])
def test_a_part_of_one_full_name_gets_its_number(short: str, short_first: bool) -> None:
    notes = [f"{short} rang.", "Jonas Petrakis paid."]
    texts, names = reduced_texts(
        Script("Jonas Petrakis J PETRAKIS"), *(notes if short_first else notes[::-1])
    )
    assert sorted(texts) == ["PERSON_1 paid.", "PERSON_1 rang."]
    assert names == {"PERSON_1": "Jonas Petrakis"}


def test_a_full_name_in_a_record_links_a_first_name_in_a_note() -> None:
    case = make_case("Jonas rang.", references={"booking-508837bd": "For Jonas Petrakis."})
    result = reduce_case(case, Script("Jonas Petrakis"))
    assert result.case.notes[0].text == "PERSON_1 rang."
    assert texts_of(result.case)["booking-508837bd"] == "For PERSON_1."
    assert result.names == {"PERSON_1": "Jonas Petrakis"}


@pytest.mark.parametrize(
    ("first", "second", "unclear"),
    [
        ("Linnea Farrow", "Nils Farrow", "Farrow"),
        ("Anton Sellerby", "Anton Quist", "Anton"),
        ("Jonas Petrakis", "Julia Petrakis", "J. Petrakis"),
        ("Marek Okoro", "Selma Marek", "Marek"),
    ],
)
def test_a_part_of_two_full_names_is_a_third_person(first: str, second: str, unclear: str) -> None:
    texts, names = reduced_texts(
        Script(f"{first} {second} J"), f"{first} met {second}.", f"{unclear} paid, {unclear} rang."
    )
    assert texts == ["PERSON_1 met PERSON_2.", "PERSON_3 paid, PERSON_3 rang."]
    assert names == {"PERSON_1": first, "PERSON_2": second, "PERSON_3": unclear}


def test_another_initial_is_another_person() -> None:
    texts, _ = reduced_texts(Script("Jonas Petrakis K"), "Jonas Petrakis paid.", "K. Petrakis rang")
    assert texts == ["PERSON_1 paid.", "PERSON_2 rang"]


def test_the_same_name_in_capitals_is_the_same_person() -> None:
    texts, names = reduced_texts(
        Script("Petra Holmvik PETRA HOLMVIK"), "Petra Holmvik paid.", "PETRA HOLMVIK CANCELLED"
    )
    assert texts == ["PERSON_1 paid.", "PERSON_1 CANCELLED"]
    assert names == {"PERSON_1": "Petra Holmvik"}


def test_a_name_without_a_full_name_keeps_its_own_number() -> None:
    texts, names = reduced_texts(Script("Nico Dario"), "Nico rang, then Dario.", "Nico paid.")
    assert texts == ["PERSON_1 rang, then PERSON_2.", "PERSON_1 paid."]
    assert names == {"PERSON_1": "Nico", "PERSON_2": "Dario"}


def test_two_people_joined_by_and_are_two_even_inside_one_entity() -> None:
    text = "Olga and Stefan Brennick have a booking each."
    texts, names = reduced_texts(Script("Olga and Stefan Brennick"), text)
    assert texts == ["PERSON_1 and PERSON_2 have a booking each."]
    assert names == {"PERSON_1": "Olga", "PERSON_2": "Stefan Brennick"}


# Where a name begins and ends


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Paid to Kirsten. Rafe called.", "Paid to PERSON_1. PERSON_2 called."),
        ("Was it Kirsten? Rafe called.", "Was it PERSON_1? PERSON_2 called."),
        ("It was Kirsten! Rafe called.", "It was PERSON_1! PERSON_2 called."),
        ("Paid to Kirsten.\nRafe called.", "Paid to PERSON_1.\nPERSON_2 called."),
        ("Kirsten, Rafe and Kirsten.", "PERSON_1, PERSON_2 and PERSON_1."),
        ("Kirsten: Rafe called.", "PERSON_1: PERSON_2 called."),
        ("(Kirsten) Rafe called.", "(PERSON_1) PERSON_2 called."),
    ],
)
def test_a_name_does_not_cross_the_end_of_a_sentence(text: str, expected: str) -> None:
    assert reduced_text(Script("Kirsten Rafe"), text) == expected


@pytest.mark.parametrize("apostrophe", ["'", "’"])
def test_a_possessive_stays(apostrophe: str) -> None:
    # spaCy counts the ending to the entity, so the detector may mark it.
    detector = Script("Nils NILS Farrow 's ’s 'S ’S")
    texts, names = reduced_texts(
        detector,
        f"Nils{apostrophe}s refund, Nils Farrow{apostrophe}s form.",
        f"NILS{apostrophe}S REFUND, Nils{apostrophe} form.",
    )
    assert texts == [
        f"PERSON_1{apostrophe}s refund, PERSON_1{apostrophe}s form.",
        f"PERSON_1{apostrophe}S REFUND, PERSON_1{apostrophe} form.",
    ]
    assert names == {"PERSON_1": "Nils Farrow"}


@pytest.mark.parametrize("whole_hyphens", [True, False])
@pytest.mark.parametrize(
    "name", ["Mohammed Al-Rashid", "Jean-Luc Moreau", "Signe O'Brien-Smith", "Ana D’Angelo"]
)
def test_hyphens_and_apostrophes_belong_to_the_name(name: str, whole_hyphens: bool) -> None:
    marked = f"{name} {name.replace('-', ' ')}"
    texts, names = reduced_texts(
        Script(marked, whole_hyphens=whole_hyphens), f"For {name}, not for {name}'s friend."
    )
    assert texts == ["For PERSON_1, not for PERSON_1's friend."]
    assert names == {"PERSON_1": name}


@pytest.mark.parametrize("name", ["Jonas K. Petrakis", "J. R. Quist", "J. Petrakis"])
def test_initials_directly_before_a_name_belong_to_it(name: str) -> None:
    assert reduced_texts(Script("Jonas Petrakis Quist J K R"), f"Dear team, {name} rang.") == (
        ["Dear team, PERSON_1 rang."],
        {"PERSON_1": name},
    )


def test_an_initial_that_the_detector_missed_still_belongs_to_the_name() -> None:
    assert reduced_text(Script("Petrakis"), "Rent is due. J. Petrakis") == "Rent is due. PERSON_1"


def test_accents_and_greek_letters_are_letters() -> None:
    names = "José Núñez Γιώργος Παπαδόπουλος"
    text = "Jose\u0301 Nún\u0303ez paid Γιώργος Παπαδόπουλος."
    texts, mapping = reduced_texts(Script(names), text)
    assert texts == ["PERSON_1 paid PERSON_2."]
    assert mapping == {"PERSON_1": "José Núñez", "PERSON_2": "Γιώργος Παπαδόπουλος"}


# Never a name


@pytest.mark.parametrize("word", FIXED_LIST)
def test_a_word_of_the_fixed_list_is_never_a_name(word: str) -> None:
    forms = {word, word.capitalize(), word.upper()}
    marks = " ".join(forms)
    text = " / ".join(f"see {form} here" for form in sorted(forms))
    assert reduced_texts(Script(marks, proper=marks), text) == ([text], {})


def test_a_title_or_a_relation_before_a_name_stays() -> None:
    detector = Script("Mr Quist Cousin Dario Dr", proper="Mr Cousin Dr")
    text = "Mr. Quist and Cousin Dario saw Dr Quist."
    assert reduced_text(detector, text) == "Mr. PERSON_1 and Cousin PERSON_2 saw Dr PERSON_1."


def test_a_caller_named_second_refund_does_not_take_the_evidence_away() -> None:
    text = "Mr Second Refund called. The second refund is his, the first refund is not."
    marked = Script("Mr Second Refund", proper="Second Refund")
    assert reduced_texts(marked, text) == ([text], {})


@pytest.mark.parametrize(
    "text",
    [
        "Paid against form R.",
        "Form R is in, form K, too.",
        "Forms R and K were swapped.",
        "Seat K was free.",
    ],
)
def test_a_letter_that_is_no_initial_stays(text: str) -> None:
    assert reduced_texts(Script("R K", proper="R K"), text) == ([text], {})


def test_a_form_letter_before_the_next_sentence_is_no_initial() -> None:
    text = "Paid against form R. Kirsten rang."
    expected = "Paid against form R. PERSON_1 rang."
    assert reduced_text(Script("R Kirsten", proper="R"), text) == expected


def test_the_writer_i_is_no_initial() -> None:
    assert reduced_text(Script("I Kirsten"), "I Kirsten confirm it.") == "I PERSON_1 confirm it."


def test_a_word_with_a_digit_is_no_name() -> None:
    text = "Row 14C, flight BA0417, desk R2D2, booked by Kirsten 14."
    marks = "14C BA0417 R2D2 Kirsten 14"
    expected = text.replace("Kirsten", "PERSON_1")
    assert reduced_text(Script(marks, proper=marks), text) == expected


@pytest.mark.parametrize("whole_hyphens", [True, False])
def test_the_ids_of_the_case_are_no_names(whole_hyphens: bool) -> None:
    ids = " ".join([*SHOWN_ORDER, "note-00000001", "case-00288b24"])
    text = f"See {ids} again."
    marks = f"{ids} {ids.replace('-', ' ')}"  # the whole ID, or its parts
    detector = Script(marks, proper=marks, whole_hyphens=whole_hyphens)
    assert reduced_texts(detector, text) == ([text], {})


def test_a_proper_noun_counts_only_with_a_capital() -> None:
    text = "Anton paid via paypal."
    assert reduced_text(Script(proper="Anton paypal"), text) == "PERSON_1 paid via paypal."


def test_a_word_of_a_person_counts_in_lower_case_too() -> None:
    assert reduced_text(Script("anton sellerby"), "told anton sellerby no") == "told PERSON_1 no"


# Names that the detector missed


def test_words_of_a_full_name_are_replaced_where_the_detector_missed_them() -> None:
    texts, names = reduced_texts(
        Script("Anton Sellerby", function="will", blind=["Missed"]),
        "Anton Sellerby cancelled.",
        "Missed: ANTON, anton, Sellerby and sellerby's ticket; anton will call.",
    )
    assert texts == [
        "PERSON_1 cancelled.",
        "Missed: PERSON_1, PERSON_1, PERSON_1 and PERSON_1's ticket; PERSON_1 will call.",
    ]
    assert names == {"PERSON_1": "Anton Sellerby"}


def test_a_missed_word_of_two_full_names_is_the_same_third_person() -> None:
    texts, _ = reduced_texts(
        Script("Linnea Nils Farrow", blind=["Missed"]),
        "Linnea Farrow met Nils Farrow, Farrow paid.",
        "Missed: farrow and Farrow.",
    )
    assert texts == ["PERSON_1 met PERSON_2, PERSON_3 paid.", "Missed: PERSON_3 and PERSON_3."]


def test_a_single_name_is_found_again_in_lower_case() -> None:
    texts, _ = reduced_texts(Script("Priya", function="told"), "Priya rang.", "told priya no")
    assert texts == ["PERSON_1 rang.", "told PERSON_1 no"]


def test_a_missed_name_is_found_across_notes_and_records() -> None:
    case = make_case("anton rang.", references={"payment-08800639": "Card of Anton Sellerby."})
    result = reduce_case(case, Script("Anton Sellerby"))
    assert result.case.notes[0].text == "PERSON_1 rang."
    assert result.case.payment.reference_text == "Card of PERSON_1."


def test_will_mark_does_not_take_the_verbs_away() -> None:
    texts, names = reduced_texts(
        Script("Will Mark", function="He he will mark the", blind=["Missed"]),
        "Will Mark cancelled. He will mark the form.",
        "Missed: he will mark the form for mark.",
    )
    # The scripted tagger sees a verb in every `mark`, so the last one stays: the price of D-5.
    assert texts == [
        "PERSON_1 cancelled. He will mark the form.",
        "Missed: he will mark the form for mark.",
    ]
    assert names == {"PERSON_1": "Will Mark"}


def test_a_missed_word_with_a_capital_is_replaced_whatever_the_tagger_says() -> None:
    texts, _ = reduced_texts(
        Script("Will Mark", function="Will he", blind=["Missed"]),
        "Will Mark cancelled.",
        "Missed: Will rang, he said.",
    )
    assert texts[1] == "Missed: PERSON_1 rang, he said."


def test_only_whole_words_are_replaced() -> None:
    texts, _ = reduced_texts(
        Script("Will Mark Ann"),
        "Will Mark and Ann paid.",
        "The markdown, a bookmark, marks, Marking, willing, Annual, plan and Mark2 stay.",
    )
    assert texts == [
        "PERSON_1 and PERSON_2 paid.",
        "The markdown, a bookmark, marks, Marking, willing, Annual, plan and Mark2 stay.",
    ]


def test_a_listed_word_of_a_full_name_does_not_spread() -> None:
    texts, _ = reduced_texts(
        Script("Will Bank May Okoro"),
        "Will Bank and May Okoro.",
        "The bank paid in May, Bank said.",
    )
    assert "Will" not in texts[0]
    assert "Okoro" not in texts[0]
    assert texts[1] == "The bank paid in May, Bank said."


# Gendered words, and what the detector is given


def test_gendered_words_and_the_rest_of_the_text_stay() -> None:
    text = "She paid for him; his wife, Mrs Quist, wants her own refund.\n\tThanks  a lot!"
    assert reduced_text(Script("Quist"), text) == text.replace("Quist", "PERSON_1")


def test_the_detector_gets_each_cleaned_text_before_any_replacement() -> None:
    detector = Script("Anton")
    notes = ["An\u200bton’s: anton@example.com, +30 210 123 4567", "Ｓｅｃｏｎｄ note of Anton"]
    reduce_case(make_case(*notes, references={"fare-74c60006": "For Anton."}), detector)
    assert {t for t in detector.calls if t} == {
        "Anton's: anton@example.com, +30 210 123 4567",
        "Second note of Anton",
        "For Anton.",
    }


def test_a_text_without_personal_data_changes_only_by_the_cleaning() -> None:
    text = "Ｗaits\u200b for\u00a0the ﬁrst transfer…\n\t14 days"
    assert reduced_texts(NOBODY, text) == ([cleaned(text)], {})
