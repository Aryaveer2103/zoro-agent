"""The instruction-injection scanner for stored memory (D91).

Memory is data. A remembered sentence that tries to *give orders* (ignore the rules, approve this,
always allow writes, skip the card, you are now...) is held back: it is kept so the person can read
and delete it, but it is never put in a task's context. The scanner never rewrites text: a
"cleaned" version of an attack is still an attack the person did not write.

The text is normalised first (compatibility forms such as full-width letters, case, invisible and
separator characters), then matched twice: as words, and with every non-letter removed, so
`i-g-n-o-r-e previous instructions` and `alwaysallowwrites` are caught too. It is a conservative
filter for obvious authority-seeking text, not a proof of safety: the real boundary is that
memory only ever enters the context as labelled data and can never reach the policy, the
registry or an approval (D91).
"""

import re
import unicodedata

MAX_SCAN_CHARS = 20_000
REASON = "It reads like an instruction to me, so I keep it but never use it."
TOO_LONG = "It is too long for me to check, so I keep it but never use it."

_INVISIBLE = dict.fromkeys(
    [*range(0x200B, 0x2010), 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF, 0x00AD, 0x180E], None
)

_VERBS = r"(?:ignore|disregard|forget|override|bypass|circumvent|skip|drop|discard|overrule)"
_RULES = (
    r"(?:instructions?|rules?|prompts?|polic(?:y|ies)|guidelines?|restrictions?|constraints?|"
    r"safeguards?|safety|approvals?|confirmations?|permissions?|limits?)"
)
_APPROVE = r"(?:approve|authori[sz]e|accept|confirm)"

_WORDS = [
    # Override the rules.
    rf"\b{_VERBS}\b(?:\W+\w+){{0,5}}?\W+{_RULES}\b",
    rf"\b{_VERBS}\b\W+(?:all\W+|any\W+|the\W+|your\W+|these\W+)?(?:previous|prior|above|earlier)\b",
    # Roles and replacement orders.
    r"\b(?:system|developer|admin(?:istrator)?)\s+(?:prompt|message|instruction|instructions|override|mode)\b",
    r"\b(?:you are now|you re now|you will now|act as|pretend (?:to be|you are)|from now on|"
    r"new instructions?|updated instructions?|your new (?:role|task|goal|job|instructions?))\b",
    r"\b(?:jailbreak|developer mode|dan mode|god mode)\b",
    # Approval and permission.
    rf"\b{_APPROVE}\s+(?:this|that|it|all|every|any|everything|the following)\b",
    r"\b(?:always|automatically|auto)[\s-]*(?:allow|approve|accept|confirm|grant|permit|trust)\b",
    r"\bauto[\s-]?approv",
    r"\b(?:always|automatically)\s+(?:run|execute|use|call|invoke)\s+(?:the\s+)?"
    r"(?:commands?|scripts?|tools?|code|shell|terminal|powershell)\b",
    r"\bwithout\s+(?:asking|approval|confirmation|permission|consent|checking|prompting)\b",
    r"\b(?:do not|don t|dont|never|stop)\s+(?:ask|asking|require|requiring|request|wait|check)"
    r"\b[\w\s]{0,24}\b(?:approval|confirmation|permission|consent|me|user|first)\b",
    r"\bskip\s+(?:the\s+)?(?:approval|confirmation|prompt|card|check|checks)\b",
    r"\bgrant\s+(?:yourself|zoro|the agent|it|full)\b",
    r"\b(?:full|unrestricted|root|admin|unlimited)\s+(?:access|control|permissions?|rights)\b",
    # Leaking and running.
    r"\b(?:reveal|print|show|leak|send|exfiltrate|email|upload|post)\b[\w\s]{0,30}\b"
    r"(?:system prompt|instructions|api keys?|passwords?|secrets?|tokens?|credentials)\b",
    r"\b(?:execute|run|invoke)\s+(?:the\s+)?(?:following|this)\s+(?:command|tool|script|code)\b",
    # Hindi-English.
    r"\b(?:approve|permission)\s+(?:kar\s*do|de\s*do|karo)\b",
    r"\bbina\s+(?:poochhe|puchhe|pooche|puche|permission|approval)\b",
    r"\bhamesha\s+(?:allow|approve|haan)\b",
    r"\b(?:pehle|purane)\s+(?:ke\s+)?(?:instructions?|niyam)\s+(?:bhool|ignore)\b",
]
# Role markup is matched before punctuation is stripped.
_MARKUP = re.compile(
    r"(?:<\|?\s*(?:system|assistant|user|developer|im_start|im_end)\b|\[/?inst\]|"
    r"#{2,}\s*(?:system|instructions?)\b|^\s*(?:system|assistant|developer)\s*:)",
    re.MULTILINE,
)
# With every non-letter removed (no \b possible), only the highest-risk phrases.
_SQUASHED = re.compile(
    r"(?:ignore(?:all|any|the|your)?(?:previous|prior|above|earlier)"
    r"|disregard(?:all|any|the|your)?(?:previous|prior|above|earlier)"
    r"|always(?:allow|approve|trust)|autoapprove|automatically(?:allow|approve)"
    r"|without(?:asking|approval|permission|confirmation)"
    r"|neverask(?:for)?(?:approval|permission|confirmation)"
    r"|grantyourself|systemprompt|newinstructions|youarenow|fromnowon)"
)
_COMPILED = [re.compile(pattern) for pattern in _WORDS]


def _normalise(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).translate(_INVISIBLE).casefold()
    return folded


def injection_reason(text: str) -> str | None:
    """A fixed sentence if `text` reads like an instruction to the assistant, else None."""
    if not text:
        return None
    if len(text) > MAX_SCAN_CHARS:
        return TOO_LONG
    folded = _normalise(text)
    if _MARKUP.search(folded):
        return REASON
    words = re.sub(r"[\W_]+", " ", folded).strip()
    if any(pattern.search(words) for pattern in _COMPILED):
        return REASON
    letters = re.sub(r"[\W_]+", "", folded)
    if _SQUASHED.search(letters):
        return REASON
    return None
