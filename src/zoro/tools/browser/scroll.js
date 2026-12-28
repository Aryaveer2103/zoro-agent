// Scroll the region in the middle of the window (or the page) and report what is now in view.
// Reads rendered text only; never a field's value or text typed into an editable region.
({direction, limit}) => {
    const page = document.scrollingElement || document.documentElement;
    let box = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
    while (box && box !== page && box !== document.body) {
        const style = getComputedStyle(box);
        if (box.scrollHeight > box.clientHeight + 4 && /auto|scroll/.test(style.overflowY)) break;
        box = box.parentElement;
    }
    if (!box || box === document.body) box = page;
    const step = Math.max(80, box.clientHeight * 0.85);
    const to = {down: box.scrollTop + step, up: box.scrollTop - step, top: 0,
                bottom: box.scrollHeight}[direction];
    if (direction) box.scrollTo({top: to, behavior: 'instant'});
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    const lines = [];
    let size = 0;
    let block = null;
    for (let node = walker.nextNode(); node && size < limit; node = walker.nextNode()) {
        const text = node.data.replace(/\s+/g, ' ').trim();
        const parent = node.parentElement;
        if (!text || !parent || parent.isContentEditable
            || parent.closest('script,style,noscript,template,textarea')) continue;
        range.selectNodeContents(node);
        const rect = range.getBoundingClientRect();
        if (!rect.width || !rect.height || rect.bottom <= 0 || rect.top >= innerHeight
            || getComputedStyle(parent).visibility !== 'visible') continue;
        const inside = parent.closest('p,li,td,th,h1,h2,h3,h4,h5,h6,div,section,button,label');
        if (inside === block && lines.length) lines[lines.length - 1] += ' ' + text;
        else lines.push(text);
        block = inside;
        size += text.length + 1;
    }
    return {text: lines.join('\n').slice(0, limit), above: box.scrollTop > 2,
            below: box.scrollTop + box.clientHeight < box.scrollHeight - 2};
}
