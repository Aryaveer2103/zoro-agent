// What speaks against "done" on this page (D183). Returns codes and a count, never page text.
// `typed`: the fields that Zoro filled on this page.
(typed) => {
    const shown = el => el.checkVisibility ? el.checkVisibility() : el.offsetParent !== null;
    const found = [];
    const busy = document.querySelectorAll('[aria-busy=true],[role=progressbar]:not([aria-valuenow])');
    if (document.readyState === 'loading' || Array.from(busy).some(shown)) found.push('loading');
    const live = typed.filter(el => el.isConnected && shown(el));
    const held = live.filter(el => (el.value ?? el.innerText).trim() !== '');
    if (held.some(el => el.getAttribute('aria-invalid') === 'true'
        || (el.matches(':user-invalid') && el.willValidate))) found.push('invalid');
    // A form that still holds what was typed was not sent, or was sent without a required part.
    const forms = new Set(held.map(el => el.form).filter(Boolean));
    for (const form of forms) {
        if (Array.from(form.elements).some(el => el.required && el.willValidate && shown(el)
            && el.validity.valueMissing)) { found.push('missing'); break; }
    }
    return found;
}
