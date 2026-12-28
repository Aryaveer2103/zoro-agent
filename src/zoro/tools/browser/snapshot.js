// One pass over the live DOM selects visible candidates and summarizes them together, so each
// returned node is exactly the node that was summarized. A browser round trip per candidate
// made large pages take seconds; scanning before filtering hid content behind hidden menus.
// Compact common accessible-name/role approximation, not the full accessibility algorithm.
// No HTML, input values, editable-region text, passwords, scripts, or event handlers leave
// this function.
// `known` holds the nodes exported by the previous capture; the result says which of them each
// node is (or -1), so an ID stays with its exact node. Identity only: nothing is matched by
// similarity and nothing is stored in the page. With `only`, one node is summarized again.
({selector, maxScan, maxElements, context, state, known, only, fromView}) => {
    const compact = (text, limit = 160) => (text || '').replace(/\s+/g, ' ').trim().slice(0, limit);
    // Labels and container names can include an editor's descendants too. Read only
    // non-editable subtrees, without mutating the live DOM or changing handle identity.
    const safeText = (node, property = 'innerText') => {
        if (!node || node.isContentEditable) return '';
        if (node.nodeType === Node.TEXT_NODE) return node.data;
        if (node.nodeType !== Node.ELEMENT_NODE) return '';
        if (node.matches('script,style,template,noscript')) return '';
        if (property === 'innerText') {
            const style = getComputedStyle(node);
            if (style.display === 'none' || style.visibility !== 'visible') return '';
        }
        if (!Array.from(node.querySelectorAll('[contenteditable]')).some(e => e.isContentEditable)) {
            return node[property] || '';
        }
        return Array.from(node.childNodes, child => safeText(child, property)).join(' ');
    };
    // Same rule as Playwright's isVisible(): rendered, visibility: visible, non-empty box.
    const hasBox = rect => rect.width > 0 && rect.height > 0;
    const visibleText = node => {
        const range = document.createRange();
        range.selectNode(node);
        return hasBox(range.getBoundingClientRect());
    };
    const visible = el => {
        const style = getComputedStyle(el);
        if (style.display === 'contents') {
            return Array.from(el.childNodes).some(node => node.nodeType === Node.ELEMENT_NODE
                ? visible(node) : node.nodeType === Node.TEXT_NODE && visibleText(node));
        }
        if (el.checkVisibility && !el.checkVisibility()) return false;
        if (style.visibility !== 'visible') return false;
        return hasBox(el.getBoundingClientRect());
    };
    const summarize = el => {
        const tag = el.tagName.toLowerCase();
        const inputType = el.getAttribute('type') || 'text';
        const roles = {a: 'link', button: 'button', select: 'combobox', textarea: 'textbox'};
        const inputRoles = {checkbox: 'checkbox', radio: 'radio', button: 'button', submit: 'button',
                            range: 'slider', number: 'spinbutton'};
        const role = compact(el.getAttribute('role') || roles[tag]
            || (tag === 'input' ? inputRoles[inputType] || 'textbox' : 'generic'), 64);
        const labelled = (el.getAttribute('aria-labelledby') || '').split(/\s+/)
            .map(id => safeText(document.getElementById(id), 'textContent')).join(' ').trim();
        const labels = Array.from(el.labels || []).map(label => safeText(label, 'textContent')).join(' ');
        // What is typed into an editable region is a field value, like an input's: it is never
        // a name (this also covers links and buttons inside a rich-text editor).
        const name = compact(el.getAttribute('aria-label') || labelled || labels
            || safeText(el) || el.getAttribute('alt')
            || el.getAttribute('title') || el.getAttribute('placeholder'));
        const attributes = {};
        for (const key of ['type', 'placeholder', 'href', 'aria-expanded', 'aria-checked']) {
            if (el.hasAttribute(key)) attributes[key] = compact(el.getAttribute(key), 200);
        }
        if (el.disabled) attributes.disabled = 'true';
        if (tag === 'select') {
            const labels = Array.from({length: Math.min(el.options.length, 10)}, (_, index) =>
                (el.options[index].label || '').replace(/\s+/g, ' ').trim());
            const shown = labels.map(label => label.slice(0, 80)).join(' | ');
            attributes.options = shown.slice(0, 200);
            if (el.options.length > 10 || labels.some(label => label.length > 80)
                || shown.length > 200) attributes.options_truncated = 'true';
        }
        if ((context || state) && tag === 'input'
            && (inputType === 'checkbox' || inputType === 'radio')) {
            // The live checked state; the attribute is only the default.
            attributes.checked = String(el.checked);
        }
        if (state && (tag === 'textarea' || (tag === 'input' && TEXT_ENTRY.has(el.type)))) {
            // dom-snapshot-v2: whether the field holds anything, never what it holds,
            // so the model can see that typing took effect.
            attributes.filled = String(el.value !== '');
        } else if (state && el.isContentEditable && !el.parentElement?.isContentEditable) {
            // The same signal for the root of an editable region; its text is never sent.
            attributes.filled = String(el.innerText.trim() !== '');
        }
        if (context) {
            // hybrid-context-v1: the nearest heading or table-row label, which separates
            // duplicate labels.
            const where = compact(nearestLabel(el), 80);
            if (where && where !== name) attributes.context = where;
        }
        return {role, name, attributes};
    };
    const TEXT_ENTRY = new Set(['text', 'email', 'password', 'search', 'tel', 'url', 'number',
                                'date', 'datetime-local', 'month', 'time', 'week']);
    const HEADING = 'h1,h2,h3,h4,h5,h6,[role=heading],legend,caption';
    const nearestLabel = el => {
        // Walk up at most 6 ancestors, stopping at landmarks, so each element costs a few
        // bounded queries. Inside a table row, the row's first cell names the row.
        let node = el.parentElement;
        for (let depth = 0; node && depth < 6; depth++, node = node.parentElement) {
            if (node.tagName === 'TR') {
                const cell = node.querySelector('th,td');
                if (cell && !cell.contains(el)) return safeText(cell);
            }
            let before = null;
            for (const heading of node.querySelectorAll(HEADING)) {
                if (heading.contains(el)) continue;
                if (!(heading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
                before = heading;
            }
            if (before) return safeText(before);
            if (node.matches('main,nav,header,footer,aside,form,body,[role=main],[role=dialog]')) {
                break;
            }
        }
        return '';
    };
    if (only) return only.isConnected && visible(only) ? summarize(only) : null;
    const elements = [];
    const summaries = [];
    const indexes = new Map((known || []).map((el, index) => [el, index]));
    let scanned = 0;
    let truncated = false;
    let skipped = false;
    // Document order, entering open shadow roots like Playwright's CSS locators do.
    const walk = root => {
        for (const el of root.querySelectorAll('*')) {
            if (truncated) return;
            if (el.matches(selector)) {
                if (++scanned > maxScan) { truncated = true; return; }
                if (visible(el)) {
                    // After browser.scroll: start at the window, so later elements are reachable.
                    if (fromView && el.getBoundingClientRect().bottom <= 0) {
                        skipped = true;
                        continue;
                    }
                    if (elements.length === maxElements) { truncated = true; return; }
                    elements.push(el);
                    summaries.push(summarize(el));
                }
            }
            if (el.shadowRoot) walk(el.shadowRoot);
        }
    };
    walk(document);
    const same = elements.map(el => indexes.has(el) ? indexes.get(el) : -1);
    return {elements, summaries, truncated: truncated || skipped, same};
}
