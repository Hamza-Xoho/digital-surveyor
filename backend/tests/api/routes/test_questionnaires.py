"""Tests for questionnaire API endpoints."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.api.routes.questionnaires import _generate_questions


class TestGenerateQuestions:
    """Test the question generation logic."""

    def test_returns_question_list(self):
        """Questions are returned as a list of dicts."""
        q = type("Q", (), {"prefilled_json": None, "pickup_postcode": "BN1 8YJ"})()
        questions = _generate_questions(q)
        assert isinstance(questions, list)
        assert len(questions) >= 5

    def test_questions_have_required_fields(self):
        """Each question has id, text, type."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        for question in questions:
            assert "id" in question
            assert "text" in question
            assert "type" in question

    def test_has_property_type_question(self):
        """Includes property type question."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        ids = [q["id"] for q in questions]
        assert "property_type" in ids

    def test_has_floor_level_question(self):
        """Includes floor level question."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        ids = [q["id"] for q in questions]
        assert "floor_level" in ids

    def test_has_parking_question(self):
        """Includes parking question."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        ids = [q["id"] for q in questions]
        assert "parking_available" in ids

    def test_has_carry_distance_question(self):
        """Includes carry distance question."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        ids = [q["id"] for q in questions]
        assert "carry_distance" in ids

    def test_has_access_restrictions_question(self):
        """Includes access restrictions question."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        ids = [q["id"] for q in questions]
        assert "access_restrictions" in ids

    def test_has_large_items_question(self):
        """Includes large items question."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        ids = [q["id"] for q in questions]
        assert "large_items" in ids

    def test_multiselect_questions_have_options(self):
        """Multiselect questions have options list."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        for question in questions:
            if question["type"] == "multiselect":
                assert "options" in question
                assert len(question["options"]) >= 2

    def test_select_questions_have_options(self):
        """Select questions have options list."""
        q = type("Q", (), {"prefilled_json": None})()
        questions = _generate_questions(q)
        for question in questions:
            if question["type"] == "select":
                assert "options" in question
                assert len(question["options"]) >= 2
