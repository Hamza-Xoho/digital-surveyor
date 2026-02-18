"""Tests for assessment heatmap service."""

import uuid

import pytest
from unittest.mock import MagicMock, patch

from app.services.heatmap import (
    get_constraint_heatmap,
    get_feedback_heatmap,
)


class TestGetConstraintHeatmap:
    def test_returns_empty_for_no_data(self):
        """Empty DB returns empty list."""
        session = MagicMock()
        session.exec.return_value.all.return_value = []

        result = get_constraint_heatmap(session=session)
        assert result == []

    def test_maps_severity_to_weight(self):
        """RED constraints get weight 1.0, AMBER gets 0.5."""
        session = MagicMock()
        session.exec.return_value.all.return_value = [
            ("height", "RED", 3.5, "Low bridge", 51.0, -0.1),
            ("width", "AMBER", 5.0, "Narrow road", 51.1, -0.2),
            ("gradient", "GREEN", 8.0, "Steep hill", 51.2, -0.3),
        ]

        result = get_constraint_heatmap(session=session)
        assert len(result) == 3
        assert result[0]["weight"] == 1.0  # RED
        assert result[1]["weight"] == 0.5  # AMBER
        assert result[2]["weight"] == 0.2  # GREEN

    def test_includes_lat_lon(self):
        """Each point has lat/lon coordinates."""
        session = MagicMock()
        session.exec.return_value.all.return_value = [
            ("height", "RED", 3.5, "Low bridge", 51.0, -0.1),
        ]

        result = get_constraint_heatmap(session=session)
        assert result[0]["lat"] == 51.0
        assert result[0]["lon"] == -0.1

    def test_skips_null_coordinates(self):
        """Points without coordinates are skipped."""
        session = MagicMock()
        session.exec.return_value.all.return_value = [
            ("height", "RED", 3.5, "Low bridge", None, None),
        ]

        result = get_constraint_heatmap(session=session)
        assert result == []


class TestGetFeedbackHeatmap:
    def test_returns_empty_for_no_data(self):
        """Empty DB returns empty list."""
        session = MagicMock()
        session.exec.return_value.all.return_value = []

        result = get_feedback_heatmap(session=session)
        assert result == []

    def test_maps_feedback_data(self):
        """Feedback is correctly mapped to heatmap points."""
        mock_fb = MagicMock()
        mock_fb.latitude = 51.0
        mock_fb.longitude = -0.1
        mock_fb.reported_severity = "RED"
        mock_fb.constraint_type = "height"
        mock_fb.access_difficulty = "hard"
        mock_fb.description = "Very low bridge"
        mock_fb.driver_name = "John"

        session = MagicMock()
        session.exec.return_value.all.return_value = [mock_fb]

        result = get_feedback_heatmap(session=session)
        assert len(result) == 1
        assert result[0]["lat"] == 51.0
        assert result[0]["weight"] == 1.0  # RED or hard
        assert result[0]["driver"] == "John"

    def test_difficulty_weight(self):
        """Hard access difficulty gets weight 1.0."""
        mock_fb = MagicMock()
        mock_fb.latitude = 51.0
        mock_fb.longitude = -0.1
        mock_fb.reported_severity = None
        mock_fb.constraint_type = None
        mock_fb.access_difficulty = "hard"
        mock_fb.description = "Difficult access"
        mock_fb.driver_name = "Jane"

        session = MagicMock()
        session.exec.return_value.all.return_value = [mock_fb]

        result = get_feedback_heatmap(session=session)
        assert result[0]["weight"] == 1.0
