"""Check the tags that a prompt's ROLE section names.

The ROLE section of a unit prompt names the approved tag after the words "Spec tag:",
and it may name other approval tags beside it. jig start and jig validate prompt both
check the section with the code here, so that a prompt which jig validate passes is not
refused by jig start for its tags, and the two print the same refusal text.

Two checks live here. The first finds the words "Spec tag:" split over two lines: jig
start reads the tag only where the two words stand on one line, so a prompt that wraps
them names no tag at all. The second checks the form of each word that looks like an
approval tag, so that a mistyped tag or a placeholder such as spec-p4rN is refused
instead of being skipped. Whether a tag exists on origin is left to jig start, because
only it reads origin.
"""

import re

# "Spec" as the last word of a line, then "tag:" as the first word of the next line,
# after any indent that a continuation line of the section carries.
SPLIT = re.compile(r"(?<![\w-])Spec[ \t]*\n[ \t]*tag:")

# A spec tag approves the specs of a phase (spec-pN) or of a version line (spec-X.Y),
# and the suffix rM marks a revision. The number of a phase can carry one lower-case
# letter, for a phase between two numbered ones, as spec-pNx; in spec-p<N>r<M> the
# r starts the revision.
SPEC_FORM = r"spec-p[0-9]+[a-z]?(?:r[0-9]+)?|spec-[0-9]+\.[0-9]+(?:r[0-9]+)?"
# The tag that closes a phase.
IMPL_FORM = r"impl-p[0-9]+[a-z]?"
SPEC_FORM_NAMES = "spec-pN, spec-p<N>r<M>, spec-pNx, spec-pNxrM, spec-X.Y or spec-X.YrM"
PHASE_FORM_NAMES = "spec-pN, spec-p<N>r<M>, impl-pN, spec-pNx, spec-pNxrM or impl-pNx"

# The word after "Spec tag:" when it starts like a spec tag.
SPEC_TAG_WORD = re.compile(r"Spec tag:\s*(spec-[\w.-]*)")
# A word anywhere in the section that starts like a phase tag. A reader that looks only
# for the valid forms would skip a word with a capital letter, two letters after the
# phase number or a placeholder letter, so a mistyped tag would go unchecked.
PHASE_TAG_WORD = re.compile(r"(?<![\w-])(?:spec|impl)-p[0-9][\w.-]*")


def split_line(text):
    """Return the index, from 0, of the line of text that ends with "Spec" when the next
    line starts with "tag:", or None when no line does."""
    match = SPLIT.search(text)
    return None if match is None else text.count("\n", 0, match.start())


def form_failures(role):
    """Return each word of the ROLE section role that has no tag form, as a list of
    pairs: the index, from 0, of the line of role that holds the word, and the text of
    the refusal for it.

    The word after "Spec tag:" must have a spec form; every word that starts like a
    phase tag must have a phase form. A full stop at the end of a word ends the sentence
    and is not part of the tag. A word gets one refusal only, so the word after "Spec
    tag:" that fails as a spec tag is not checked again as a phase tag.
    """
    failures = []
    failed_at = None
    named = SPEC_TAG_WORD.search(role)
    if named:
        tag = named[1].rstrip(".")
        if not re.fullmatch(SPEC_FORM, tag):
            failed_at = named.start(1)
            failures.append((role.count("\n", 0, failed_at),
                             f"the spec tag {tag} on the ROLE line is not {SPEC_FORM_NAMES}"))
    for word in PHASE_TAG_WORD.finditer(role):
        tag = word[0].rstrip(".")
        if word.start() != failed_at and not re.fullmatch(rf"{SPEC_FORM}|{IMPL_FORM}", tag):
            failures.append((role.count("\n", 0, word.start()),
                             f"the tag {tag} on the ROLE line is not {PHASE_FORM_NAMES}"))
    return failures
