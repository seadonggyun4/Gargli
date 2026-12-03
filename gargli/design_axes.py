"""Bounded, descriptive evidence for the existing design comparison."""

# Compare visible native tables in document order. Keep counts and a small row/cell prefix;
# table content and form data never enter this observation. If scanning exceeds a bound,
# discard this optional observation rather than assert that two incomplete counts differ.
_TABLES = """root => {
  const visible = e => e.checkVisibility({checkVisibilityCSS:true,checkOpacity:true}) && e.getClientRects().length;
  const tables = [], walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
  let visited = 0;
  for (let e=root; e; e=walker.nextNode()) {
    if (++visited > 4096) return null;
    if (e.tagName !== 'TABLE' || !visible(e)) continue;
    if (tables.length >= 8 || e.rows.length > 512) return null;
    const rows=[];
    for (const row of e.rows) {
      if (!visible(row)) continue;
      if (row.cells.length > 128) return null;
      const cells=[];
      for (const cell of row.cells) {
        if (visible(cell)) cells.push([cell.tagName === 'TH' ? 1 : 0, cell.colSpan, cell.rowSpan]);
      }
      rows.push([cells.length, cells.slice(0,12)]);
    }
    tables.push([rows.length, rows.slice(0,24)]);
  }
  return tables;
}"""


def collect_tables(region):
    from playwright.sync_api import Error
    try:
        return region.evaluate(_TABLES)
    except Error:
        return None


def _sample(record, maximum_count, prefix):
    if not isinstance(record, list) or len(record) != 2:
        return False
    count, samples = record
    return (type(count) is int and 0 <= count <= maximum_count and isinstance(samples, list)
            and len(samples) == min(count, prefix))


def _valid_tables(tables):
    if not isinstance(tables, list) or len(tables) > 8:
        return False
    for table in tables:
        if not _sample(table, 512, 24):
            return False
        for row in table[1]:
            if not _sample(row, 128, 12):
                return False
            for cell in row[1]:
                if (not isinstance(cell, list) or len(cell) != 3 or not all(type(x) is int for x in cell)
                        or cell[0] not in (0, 1) or not 1 <= cell[1] <= 1000 or not 0 <= cell[2] <= 65534):
                    return False
    return True


def table_difference(reference, current):
    """Report a bounded first structural difference at a position, without inferring semantic identity."""
    if not _valid_tables(reference) or not _valid_tables(current):
        return None
    result = {}
    if len(reference) != len(current):
        result["table_count"] = [len(reference), len(current)]
    for ti, (a, b) in enumerate(zip(reference, current), 1):
        where = {"table": ti}
        if a[0] != b[0]:
            where["visible_row_count"] = [a[0], b[0]]
        for ri, (ra, rb) in enumerate(zip(a[1], b[1]), 1):
            if ra == rb:
                continue
            where["row"] = ri
            if ra[0] != rb[0]:
                where["visible_cell_count"] = [ra[0], rb[0]]
            for ci, (ca, cb) in enumerate(zip(ra[1], rb[1]), 1):
                if ca != cb:
                    where["cell"] = ci
                    if ca[0] != cb[0]:
                        where["cell_kind"] = [["td", "th"][ca[0]], ["td", "th"][cb[0]]]
                    for index, field in ((1, "colspan"), (2, "rowspan")):
                        if ca[index] != cb[index]:
                            where[field] = [ca[index], cb[index]]
                    break
            break
        if len(where) > 1:
            result["first_differing_table"] = where
            break
    if result:
        result["value_order"] = ["reference", "current"]
        return result
    return None
