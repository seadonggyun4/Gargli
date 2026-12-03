"""Verify marginal pixel failures by repeating the same two independent renders."""
from math import floor


# These bounds select observations for a repeat. They never change the allowed error.
MAX_EXTRA_PIXELS = 128
MAX_EXTRA_FRACTION = 0.0001


def _same_frame(first, repeat):
    return ((first.pixels.width, first.pixels.height) == (repeat.pixels.width, repeat.pixels.height)
            and first.position_space == repeat.position_space and first.box == repeat.box
            and first.surface_evidence == repeat.surface_evidence
            and first.controls == repeat.controls
            and first.scroll_extent == repeat.scroll_extent and first.content_origin == repeat.content_origin
            and first.masked == repeat.masked and first.action_effects == repeat.action_effects)


def _measure(reference, target, repeated_reference, repeated_target):
    """Count exact RGBA values at matching coordinates without building per-pixel sets."""
    stable_mismatches = reference_variation = target_variation = 0
    images = (reference, target, repeated_reference, repeated_target)
    for ref, actual, ref_again, actual_again in zip(*(img.rgba_rows() for img in images), strict=True):
        if ref == actual and ref == ref_again and actual == actual_again:
            continue
        for r1, t1, r2, t2 in zip(ref, actual, ref_again, actual_again, strict=True):
            reference_variation += r1 != r2
            target_variation += t1 != t2
            stable_mismatches += r1 != t1 and r1 == r2 and t1 == t2
    return stable_mismatches, reference_variation, target_variation


def _unverified(summary, stability, observed):
    # Keep auditable initial/repeat measurements. Do not issue CSS edits or
    # progress signals for discrepancies the checker could not reproduce.
    return {"status": "UNVERIFIED", "code": "DESIGN_RENDER_UNSTABLE",
            "observed": observed, "evidence": summary["evidence"],
            "visual_evidence": {"threshold": summary["visual_evidence"]["threshold"],
                                "render_stability": stability}}


def classify(result, reference, target, repeat_reference, repeat_target):
    """Return the initial verdict or a measured uncertainty. A repeat cannot grant PASS."""
    if result["code"] != "DESIGN_MISMATCH":
        return result
    evidence = result["visual_evidence"]
    # An unverified x/y frame (`None`) cannot turn marginal pixel noise
    # into a confirmed defect. Repeat the independent pixel measurement.
    if (evidence["geometry_within_tolerance"] is False or evidence.get("controls_match") is not True
            or evidence["unmatched_extent_pixels"] != 0):
        return result
    area = reference.pixels.width * reference.pixels.height
    maximum = evidence["threshold"]["maximum"]
    changed = evidence["changed_pixels"]
    over = changed - floor(maximum * area)
    if not 0 < over <= min(MAX_EXTRA_PIXELS, max(1, floor(MAX_EXTRA_FRACTION * area))):
        return result
    stability = {"original_changed_pixels": changed, "pixel_count": area}
    try:
        repeated_reference = repeat_reference()
        repeated_target = repeat_target()
    except (ValueError, OSError):
        return _unverified(result, stability, "The independent repeat could not observe the same local scene.")
    stability.update({"reference_repeat_sha256": repeated_reference.pixels.sha256,
                      "target_repeat_sha256": repeated_target.pixels.sha256})
    if not _same_frame(reference, repeated_reference) or not _same_frame(target, repeated_target):
        return _unverified(result, stability, "The viewport contents, geometry or controls changed between captures.")
    if (reference.pixels.sha256 == repeated_reference.pixels.sha256
            and target.pixels.sha256 == repeated_target.pixels.sha256):
        stable, ref_variation, target_variation = changed, 0, 0
    else:
        stable, ref_variation, target_variation = _measure(
            reference.pixels, target.pixels, repeated_reference.pixels, repeated_target.pixels)
    stability.update({"stable_changed_pixels": stable, "reference_variation_pixels": ref_variation,
                      "target_variation_pixels": target_variation})
    if stable / area > maximum:
        return {**result, "visual_evidence": {**evidence, "render_stability": stability}}
    return _unverified(result, stability,
                       f"Independent renders varied at {ref_variation} reference and {target_variation} target "
                       f"pixels. Only {stable}/{area} pixels consistently differed, inside the original limit. "
                       "Review rendering stability before asking for a product change.")
