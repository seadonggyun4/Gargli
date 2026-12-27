# Identify the form, applicant and jurisdiction on each printed page

A grouped screen state can review the original A4 PDF produced by a print control. When the form places its title, record ID and jurisdiction in a single header row, configure `identity_template` in that control's `print_job` outcome. The expected roster and jurisdiction come from the reviewed synthetic fixture.

```json
{
  "kind": "print_job",
  "identity_template": {
    "title": "【검수 결과표】",
    "label": "기록번호",
    "separator": "·",
    "jurisdiction": "site-a"
  },
  "expected_ids": [
    "SYN-site-a-001",
    "SYN-site-a-002",
    "SYN-site-a-003"
  ]
}
```

For example, the second page must contain the following complete line in its extracted text.

```text
【검수 결과표】 기록번호 SYN-site-a-002 · site-a
```

The title, field label and separator are case-sensitive literals. Poppler's layout output can add spaces between printed columns. Gargli trims surrounding ASCII spaces and tabs, and treats runs of those characters within a line as one space. It preserves line breaks, punctuation and Unicode text. Each page must have exactly one complete identity row starting with the reviewed title and label. A mention in body text cannot supply the row. Use one to 96 letters, digits, underscores, dots or hyphens for each synthetic identifier, starting with a letter, digit or underscore.

| Observed original PDF | Judgment |
| --- | --- |
| All A4 pages identify the expected applicant in order and the expected jurisdiction | The identity check passes. The existing page count, size and visual comparisons still apply. |
| A complete reviewed row identifies another applicant or a different order | FAIL with `print_record_order` |
| A complete reviewed row identifies another jurisdiction | FAIL with `print_jurisdiction` |
| Missing reviewed title, repeated identity rows, a split or malformed row, or unreadable text | UNVERIFIED |

Existing contracts using `identity_label` retain their standalone `Label: ID` format. Choose one identity format per control side. Both formats require the original, attributable virtual print job and preserve the registered pixel tolerance. The PDF bytes and extracted applicant values remain within the trusted collector and scorer. [Reviewed print control workflow](design-reviewed-controls.md)
