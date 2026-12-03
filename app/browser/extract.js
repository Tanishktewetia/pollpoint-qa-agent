(root) => {
  // Tag actual controls, not guessed text selectors. IDs remain stable across
  // repeated extraction of this DOM and are regenerated after navigation.
  const visible = el => !!(el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
  const text = el => (el?.innerText || el?.textContent || '').replace(/\s+/g, ' ').trim();
  const labelText = el => {
    const copy = el.cloneNode(true);
    copy.querySelectorAll('input, select, textarea, button').forEach(x => x.remove());
    return text(copy);
  };
  const tag = el => {
    if (!el.dataset.surveyAgentId) el.dataset.surveyAgentId = 'q' + Math.random().toString(36).slice(2);
    return `[data-survey-agent-id="${el.dataset.surveyAgentId}"]`;
  };
  const label = el => {
    const labelled = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
      .map(id => text(document.getElementById(id))).join(' ');
    return labelled || el.getAttribute('aria-label') || Array.from(el.labels || []).map(labelText).join(' ') || '';
  };
  const container = el => el.closest('[data-question], .survey-question, .question, fieldset, [role="group"], [role="radiogroup"]');
  const decline = el => {
    const group = container(el);
    if (!group) return null;
    return Array.from(group.querySelectorAll('input[type="checkbox"]'))
      .find(cb => /^(prefer not to say|prefer not to answer)$/i.test(label(cb))) || null;
  };
  const controls = Array.from(root.querySelectorAll('input, textarea, select, [role="combobox"], [role="slider"], [role="radiogroup"], [role="radio"]'))
    .filter(el => visible(el) && (!el.disabled || (decline(el)?.checked && el.type !== 'checkbox')) && !el.readOnly &&
      !(el.getAttribute('role') === 'radiogroup' && el.querySelector('input[type="radio"]')) &&
      !['hidden', 'submit', 'button', 'reset'].includes(el.type));
  const results = [], seen = new Set();
  for (const el of controls) {
    if (seen.has(el)) continue;
    // Custom ARIA radio groups (e.g. 1-9 scales built from div[role=radio])
    // belong to the question wrapping the group, not to the group itself.
    const ariaRadios = el.getAttribute('role') === 'radiogroup'
      ? Array.from(el.querySelectorAll('[role="radio"]')).filter(visible)
      : el.getAttribute('role') === 'radio' ? [el] : [];
    const group = ariaRadios.length ? (container(el.parentElement) || el.closest('[role="radiogroup"]') || el.parentElement || el) : container(el);
    const optOut = decline(el);
    const primary = group && Array.from(group.querySelectorAll('input:not([type="checkbox"]):not([type="radio"]),textarea,select')).find(x => visible(x));
    // A demographic's opt-out toggle is an alternative, not another question.
    if (el === optOut && primary) { seen.add(el); continue; }
    const nativeType = el.tagName === 'SELECT' ? 'dropdown' : el.tagName === 'TEXTAREA' ? 'text' : el.type;
    let type = ariaRadios.length ? 'radio' : nativeType || 'unsupported';
    if (['search', 'tel', 'url'].includes(type)) type = 'text';
    if (!['radio', 'checkbox', 'text', 'number', 'email', 'date', 'range', 'dropdown'].includes(type)) type = 'unsupported';
    let members = [el];
    if (ariaRadios.length) {
      members = ariaRadios;
    } else if (type === 'radio') {
      members = controls.filter(x => x.type === 'radio' && (el.name ? x.name === el.name && x.form === el.form : container(x) === group));
    } else if (type === 'checkbox' && group) {
      members = controls.filter(x => x.type === 'checkbox' && container(x) === group);
    }
    members.forEach(x => seen.add(x));
    const heading = group?.querySelector('[data-question-text], legend, .question-text, .prompt, h1, h2, h3, h4, p');
    const visualRoot = group || el.closest('form') || root;
    const visuals = Array.from(visualRoot.querySelectorAll('img, [role=img], picture source'))
      .filter(visible)
      .slice(0, 6)
      .map(image => ({
        src: image.currentSrc || image.src || image.getAttribute('src') || image.getAttribute('srcset')?.split(',')[0]?.trim().split(' ')[0] || '',
        alt: image.getAttribute('alt') || image.getAttribute('aria-label') || image.getAttribute('title') || '',
      }))
      .filter(image => image.src || image.alt);
    const groupLabel = group ? label(group) : '';
    const groupText = group ? text(group) : '';
    const prompt = (members.length > 1 || type === 'radio' || type === 'checkbox') ? text(heading) || groupLabel || label(el) : label(el) || text(heading) || groupLabel;
    const locator = tag(el);
    let option_controls = [];
    if (ariaRadios.length) {
      option_controls = ariaRadios.map(x => ({text: x.getAttribute('aria-label') || text(x), selector: tag(x), value: x.getAttribute('data-value') || text(x)}));
    } else if (['radio', 'checkbox'].includes(type)) {
      option_controls = members.map(x => ({text: label(x) || text(x.closest('label')) || x.value, selector: tag(x), value: x.value}));
    } else if (type === 'dropdown') {
      option_controls = Array.from(el.options).filter(x => !x.disabled && x.value !== '')
        .map(x => ({text: text(x), value: x.value, index: x.index}));
    }
    results.push({
      id: locator, selector: locator, text: prompt, type, input_type: nativeType,
      options: option_controls.map(x => x.text), option_controls,
      required: members.some(x => x.required || x.getAttribute('aria-required') === 'true'),
      multiple: !!el.multiple,
      min: el.getAttribute('min'), max: el.getAttribute('max'), step: el.getAttribute('step'),
      minlength: el.getAttribute('minlength'), maxlength: el.getAttribute('maxlength'),
      pattern: el.getAttribute('pattern'), name: el.name || '', context_text: groupText, visuals,
      decline_selector: el === primary && optOut ? tag(optOut) : null,
    });
  }
  return results;
}
