#!/usr/bin/env python3
"""One-shot /solve kernel.

Usage: python kernel_solve.py <gt> <challenge>
Prints exactly one JSON line: {success, type?, challenge?, validate?, seccode?, error?}

Lives inside kernels/<version>/ so switching the active kernel swaps this logic too.
"""
import json
import sys
import time

import bili_ticket_gt_python as bt

_slide = None
_click = None


def solve_click(gt, challenge):
    global _click
    if _click is None:
        _click = bt.ClickPy()
    validate = str(_click.simple_match_retry(gt, challenge) or "").strip()
    if not validate:
        raise RuntimeError("click solver returned empty validate")
    return {"type": "click", "challenge": challenge, "validate": validate,
            "seccode": validate + "|jordan"}


def solve_slide(gt, challenge):
    global _slide
    if _slide is None:
        _slide = bt.SlidePy()
    last_err = ""
    for _ in range(1, 4):
        try:
            _slide.get_c_s(gt, challenge, None)
            _slide.get_type(gt, challenge, None)
            c, s, args = _slide.get_new_c_s_args(gt, challenge)
            new_challenge = str(args[0])
            key = _slide.calculate_key(args)
            w = _slide.generate_w(key, gt, new_challenge, c, s)
            msg, validate = _slide.verify(gt, new_challenge, w)
            validate = str(validate or "").strip()
            if validate:
                return {"type": "slide", "challenge": new_challenge,
                        "validate": validate, "seccode": validate + "|jordan"}
            last_err = "verify msg=%s" % msg
        except Exception as exc:  # noqa: BLE001
            last_err = repr(exc)
        time.sleep(1)
    raise RuntimeError("slide solve failed: " + last_err)


def main():
    gt = str(sys.argv[1] if len(sys.argv) > 1 else "").strip()
    challenge = str(sys.argv[2] if len(sys.argv) > 2 else "").strip()
    if not gt or not challenge:
        print(json.dumps({"success": False, "error": "missing gt or challenge"}))
        return
    started = time.time()
    first_err = ""
    try:
        res = solve_click(gt, challenge)
    except Exception as exc:  # noqa: BLE001
        first_err = repr(exc)
        try:
            res = solve_slide(gt, challenge)
        except Exception as exc2:  # noqa: BLE001
            print(json.dumps({"success": False, "error": str(exc2)[:500], "clickError": first_err[:200],
                              "elapsedMs": int((time.time() - started) * 1000)}))
            return
    res["success"] = True
    res["elapsedMs"] = int((time.time() - started) * 1000)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
