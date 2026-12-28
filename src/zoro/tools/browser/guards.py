"""What the browser never does, even if a person would approve it (D138).

Zoro never types a password, a one-time code or a card number, and never presses a button that
pays or orders, as far as its words say so. The person does that in the browser. The field check
uses the live element, not the model's words. The list has the usual English words and a few in
other languages; a button it does not know is a click that asks first, in every permission."""

import re

# Runs on the element itself. Returns whether it asks for a secret.
SECRET_FIELD = r"""el => {
    if (el.type === 'password') return true;
    const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
    if (/\b(cc-|current-password|new-password|one-time-code)/.test(auto)) return true;
    const words = [el.name, el.id, el.getAttribute('aria-label'), el.getAttribute('placeholder'),
        ...Array.from(el.labels || []).map(l => l.textContent)].join(' ').toLowerCase()
        .replace(/[_\-]+/g, ' ');
    return ['password', 'passcode', 'passphrase', 'cvv2?', 'cvc2?', 'csc', 'security code',
        'card ?(number|no)', 'otp', 'one ?time (code|password|pin)', 'verification code', '2fa',
        'recovery code', 'seed phrase', 'pin code']
        .some(word => new RegExp('\\b(' + word + ')\\b').test(words));
}"""

_PURCHASE = re.compile(
    r"^(buy( it)?( now)?|pay( now| with\b.*| [^a-z]?[\d.,]+.*)?|check ?out and pay|purchase( now)?|"
    r"donate( now)?|(place|submit|confirm|complete)( your| my| the)? (order|purchase|payment)|"
    r"(confirm|complete) and pay|send (money|payment)|transfer (money|funds)|"
    r"start (paid )?(subscription|membership)|subscribe (and|&) pay|order( now| and pay)?|"
    r"(buy|book|purchase|order)( \d+| your| a| the)? (tickets?|items?|now)|checkout now|"
    r"(jetzt |zahlungspflichtig |kostenpflichtig )?(kaufen|bestellen|bezahlen)|"
    r"acheter( maintenant)?|payer( maintenant)?|commander|passer (la )?commande|"
    r"comprar( ahora| agora)?|pagar( ahora| agora)?|acquista( ora)?|paga( ora)?|"
    r"nu kopen|kopen|betalen|bestellen en betalen)$"
)


def is_purchase(name: str) -> bool:
    words = " ".join(re.sub(r"[^\w$€£₹.,& ]+", " ", name.casefold()).split())
    return _PURCHASE.match(words) is not None
