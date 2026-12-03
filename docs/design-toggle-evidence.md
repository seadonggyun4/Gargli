# Comparing an accessible toggle with a clickable mockup

A text option in a prototype can already select a filter when clicked. In the implementation, the same option may expose a button role, keyboard focus and a pressed state. Counting accessibility nodes alone reports an extra button. Ignoring extra buttons can also accept a new action, an inert filter or a keyboard shortcut that selects the wrong option.

## Evidence for a match

| Question | Evidence needed |
| --- | --- |
| Is this the same option? | A unique visible choice at the corresponding position, with the same label. Its relationship to the surrounding choices and ordinary controls must be preserved. |
| Did the prototype offer this action? | A pointer interaction changes the observable selection. A decorative label provides insufficient evidence, even when it occupies exactly the same pixels. |
| Can users operate the implementation? | The implemented button is focusable and available. Pointer, Enter and Space produce the expected selection, and the programmatic pressed state tracks it. |
| Did it still perform the intended work? | Compare the relevant rendered outcome of the interaction. A business checker should exercise application-specific effects such as retrieved records, saved values or generated files. |
| Did another control or visual requirement regress? | The normal comparison still evaluates the remaining controls, declared actions, pixels, dimensions and other design axes. Each functional case keeps its own verdict. |

Gargli exercises candidate choices in local Chromium against the two staged inventories. It takes the scored screenshot and measurements before probing. For effects outside the choice group, the probe examines changes in visible rows, list items, semantic output regions and rendered text in ordinary content elements. A business-specific result rendered solely through canvas, remote state or other unobserved data needs its own checker. Ambiguous, inert or miswired controls cannot receive an accessibility match. Screen-reader usability across browser and assistive technology combinations, server authorization and real data persistence require their own tests.

## Counts in a filter label

By default, a number in a filter label contributes to its identity. A change from “Open 30 days” to “Open 60 days” can change which records the filter selects. Some prototypes also display an illustrative queue total beside the label while providing only sample records. When the original requirements establish this distinction, a reviewed design case can bind one numeric leaf to an observable local collection.

```json
{
  "toggle_count": {
    "buttons": ".filter-options .choice",
    "value": ".queue-size",
    "rows": "#tickets tbody tr",
    "key": ".ticket-number",
    "basis": "Queue design, section 2: counters illustrate the population; the table supplies sample tickets."
  }
}
```

The label around that leaf must still correspond to the prototype. After activating each choice the reference and implementation must expose the same ordered row keys. Each row needs one unique key. The displayed product count must equal its visible row count; the prototype's illustrative total must accommodate its visible sample. Duplicate keys, a hidden or ambiguous count, a wrong value and a wrong selected collection invalidate this evidence. The existing screenshot tolerance still applies to the badge pixels. Review the source basis and all four selectors when introducing this contract. A paginated or virtualized table may not expose the population needed to make this observation.

## Why these observations matter

WCAG 2.2 specifies keyboard operation and programmatically available names, roles and states. The WAI-ARIA Authoring Practices button pattern describes both Enter and Space activation and the use of `aria-pressed` for toggle state. These sources justify exercising the keyboard and inspecting the resulting state. The local choice-matching algorithm and its evidence limits are Gargli design decisions. [WCAG 2.2 keyboard](https://www.w3.org/TR/WCAG22/#keyboard) · [Name, Role, Value](https://www.w3.org/TR/WCAG22/#name-role-value) · [WAI-ARIA button pattern](https://www.w3.org/WAI/ARIA/apg/patterns/button/)

Dix, Finlay, Abowd and Beale discuss flexibility of use and multiple interaction modalities in their chapter on universal design. Applying that principle here means a keyboard user should be able to select the same filter and obtain the same records as a pointer user. An accessibility-only attribute or an unchanged screenshot cannot demonstrate that outcome. [Human–Computer Interaction, 3rd edition, chapter 10](https://www.hcibook.com/e3-docs/slides/notes-pdf/e3-chap-10-3up.pdf)

Memon, Pollack and Soffa modeled GUI tests as actions followed by comparisons of object properties. Xie and Memon subsequently found that the properties inspected and the points at which they were inspected affected fault detection. Gargli applies that idea to the transition from one choice to another. Keeping the screenshot comparison separate makes it possible to identify pages that look correct but fail keyboard or selection checks. [Automated Test Oracles for GUIs, FSE 2000](https://www.cs.umd.edu/~atif/pubs/MemonFSE2000-abstract.html) · [Designing and Comparing Automated Test Oracles for GUI-Based Software Applications, TOSEM 2007](https://www.cs.umd.edu/~atif/pubs/XieMemonTOSEM2006-abstract.html)

Ammann and Offutt describe model-driven test design, mutation testing and test oracles. The regression fixtures apply this method by changing one behavior at a time while keeping the initial appearance fixed. Examples include removing Space support, reversing the selected option, desynchronizing the pressed state and changing the destination of a neighbouring link. [Introduction to Software Testing, 2nd edition, chapters 2, 9 and 14](https://www.albany.edu/faculty/offutt/softwaretest/contents.html) · [Regression fixtures](../tests/test_gargli_toggle_equivalence.py)
