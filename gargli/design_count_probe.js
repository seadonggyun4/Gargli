// An operator may bind a numeric label leaf to a locally rendered collection.
// Only proof about the activated filter can account for its variable number.
(root, binding, side) => {
  if (!["reference", "target"].includes(side)) throw Error("unknown-count-side");
  function selected(element) {
    return binding && root.contains(element) && element.matches(binding.buttons);
  }
  const visible = element => element.getClientRects().length > 0 &&
    element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true});
  const normalize = text => text.trim().replace(/\s+/gu, " ");
  function valueNode(element) {
    const matches = element.querySelectorAll(binding.value);
    if (matches.length !== 1) throw Error("count-value-ambiguous");
    const node = matches[0];
    if (node.childElementCount || !visible(node) || !/^(?:0|[1-9][0-9]{0,8})$/.test(node.innerText.trim()))
      throw Error("count-value-unavailable");
    return node;
  }
  function label(element) {
    if (!selected(element)) return null;
    const value = valueNode(element);
    if (element.querySelectorAll("*").length > 32) throw Error("count-label-too-large");
    const before = document.createRange(), after = document.createRange();
    before.selectNodeContents(element);
    before.setEndBefore(value);
    after.selectNodeContents(element);
    after.setStartAfter(value);
    const parts = [normalize(before.toString()), normalize(after.toString())];
    if (!parts.some(Boolean) || parts.some(text => text.length > 512))
      throw Error("count-label-unavailable");
    // Encode the two literal segments separately, preserving numeric text
    // anywhere else in the item and the position of the reviewed value.
    return JSON.stringify(parts);
  }
  function verify(element) {
    if (!selected(element)) return null;
    const count = Number(valueNode(element).innerText.trim());
    const rows = root.querySelectorAll(binding.rows);
    if (!rows.length || rows.length > 512) return {valid: false, keys: []};
    const seen = new Set(), keys = [];
    for (const row of rows) {
      const fields = row.querySelectorAll(binding.key);
      if (fields.length !== 1) return {valid: false, keys: []};
      const key = normalize(fields[0].textContent);
      if (!key || key.length > 256 || seen.has(key)) return {valid: false, keys: []};
      seen.add(key);
      if (visible(row)) {
        if (!visible(fields[0])) return {valid: false, keys: []};
        keys.push(key);
      }
    }
    // A prototype may illustrate the full population using a smaller sample.
    // The product must report the measured filtered collection itself.
    return {valid: side === "target" ? keys.length === count : keys.length <= count, keys};
  }
  return {label, verify};
}
