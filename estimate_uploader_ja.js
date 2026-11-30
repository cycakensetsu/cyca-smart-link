// Translate the app's existing uploader, keeping its native input and handlers.
(() => {
  const selector = '.st-key-beginner_intake [data-testid="stFileUploaderDropzone"], .st-key-character_hub [data-testid="stFileUploaderDropzone"]';
  const browse = 'ファイルを選ぶ';
  const pickerLabels = new Set(['Browse files', 'Upload', browse]);
  // Tabs kept open during an update can still hold the original translator.
  const installed = Symbol.for('cyca.estimateUploaderJapanese.v3');
  if (document[installed]) {
    document[installed]();
    return;
  }

  function textNodes(element, translate) {
    if (!element) return;
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    let text;
    while ((text = walker.nextNode())) {
      const translated = translate(text.nodeValue);
      if (translated !== text.nodeValue) text.nodeValue = translated;
    }
  }

  function apply() {
    for (const dropzone of document.querySelectorAll(selector)) {
      for (const button of dropzone.querySelectorAll('button')) {
        const label = button.getAttribute('aria-label');
        // The current widget includes an icon's "upload" text before its label.
        const copy = button.querySelector('p') ?? button;
        if (pickerLabels.has(copy.textContent.trim()) || pickerLabels.has(label)) {
          textNodes(copy, text => pickerLabels.has(text.trim()) ? text.replace(text.trim(), browse) : text);
          button.setAttribute('aria-label', browse);
          button.setAttribute('title', browse);
        } else if (label === 'Add files') {
          button.setAttribute('aria-label', 'ファイルを追加');
          button.setAttribute('title', 'ファイルを追加');
        }
      }
      const instructions = dropzone.querySelector('[data-testid="stFileUploaderDropzoneInstructions"]');
      textNodes(instructions, text => {
        // Streamlit renders these phrases as either one or several text nodes.
        if (/^Drag and drop files? here$/.test(text)) return 'ここにファイルをドロップ';
        if (text === 'Drag and drop ') return 'ここに';
        if (/^files?$/.test(text)) return 'ファイルを';
        if (text === ' here') return 'ドロップ';
        const limit = /^Limit\s+([0-9.,]+\s*[A-Za-z]+) per file(.*)$/.exec(text);
        return limit ? '1ファイル ' + limit[1] + 'まで' + limit[2] : text;
      });
    }
  }

  document[installed] = apply;
  const observer = new MutationObserver(apply);
  // Watch native widget mounts/re-renders, not file values or user events.
  observer.observe(document.body, {childList: true, subtree: true, characterData: true});
  apply();
})();
