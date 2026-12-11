"""Pure quiz-scoring logic shared by the UI and tests."""

from collections.abc import Mapping, Sequence
from typing import Any


def score_answers(questions: Sequence[Mapping[str, Any]], answers: Mapping[int, int]) -> int:
    if not questions or len(answers) != len(questions):
        raise ValueError("Semua soal harus dijawab sebelum skor dihitung.")
    score = 0
    for index, question in enumerate(questions):
        selected = answers.get(index)
        correct = question.get("answer")
        options = question.get("options", [])
        if not isinstance(selected, int) or not 0 <= selected < len(options):
            raise ValueError(f"Jawaban soal {index + 1} tidak valid.")
        if not isinstance(correct, int) or not 0 <= correct < len(options):
            raise ValueError(f"Kunci jawaban soal {index + 1} tidak valid.")
        score += selected == correct
    return score
