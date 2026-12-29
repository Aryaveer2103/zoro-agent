// Resolves when the page has stopped changing for `quiet` ms, or after `limit` ms (D183).
// Only what a reader would notice counts: new or removed nodes, text, and a few states. A node that
// changes again and again (a clock, a cursor, a moving picture) is ignored after a few times.
({quiet, limit}) => new Promise(done => {
    const seen = new Map();
    let timer;
    const end = still => { watch.disconnect(); clearTimeout(timer); clearTimeout(last); done(still); };
    const again = () => { clearTimeout(timer); timer = setTimeout(() => end(true), quiet); };
    const watch = new MutationObserver(records => {
        let counts = false;
        for (const record of records) {
            const node = record.target.nodeType === 1 ? record.target : record.target.parentElement;
            if (!node || node.closest('video,audio,canvas,svg,script,style')) continue;
            if (record.type === 'childList' && record.addedNodes.length && !record.removedNodes.length) {
                counts = true;  // It grows: a list being filled.
                continue;
            }
            const times = (seen.get(node) || 0) + 1;
            seen.set(node, times);
            if (times <= 3) counts = true;
        }
        if (counts) again();
    });
    const last = setTimeout(() => end(false), limit);
    watch.observe(document, {subtree: true, childList: true, characterData: true, attributes: true,
        attributeFilter: ['class', 'style', 'hidden', 'disabled', 'open', 'aria-busy', 'aria-hidden',
                          'aria-expanded', 'aria-checked', 'aria-disabled', 'aria-invalid']});
    again();
})
