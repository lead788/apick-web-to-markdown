#!/usr/bin/env python3
"""웹페이지 → 마크다운 저장 — URL 목록의 본문을 읽어 깔끔한 마크다운 파일로 저장합니다. 자료 수집·RAG 준비용입니다."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from apick_lib.engine import main  # noqa: E402


def run():
    with open(os.path.join(HERE, "recipe.json"), encoding="utf-8") as fh:
        recipe = json.load(fh)
    return main(recipe, sys.argv[1:])


if __name__ == "__main__":
    sys.exit(run())
