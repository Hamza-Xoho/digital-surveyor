"""Tests for job management API endpoints."""

import uuid

import pytest
from unittest.mock import MagicMock, patch

from app.api.routes.jobs import (
    _feedback_to_dict,
    _job_to_dict,
    JobCreateRequest,
    JobUpdateRequest,
    FeedbackCreateRequest,
)


class TestJobToDict:
    def test_serialises_job(self):
        """Job is serialised to dict."""
        job = MagicMock()
        job.id = uuid.uuid4()
        job.route_id = None
        job.questionnaire_id = None
        job.customer_name = "John Doe"
        job.customer_email = "john@example.com"
        job.customer_phone = "07700 900000"
        job.pickup_postcode = "BN1 8YJ"
        job.destination_postcode = "RH12 3PQ"
        job.scheduled_date = None
        job.departure_time = "08:00"
        job.crew_size = 2
        job.crew_names = "Mike, Dave"
        job.vehicle_class = "luton_van"
        job.status = "scheduled"
        job.notes = "Ring bell twice"
        job.estimated_duration_s = 3600.0
        job.actual_duration_s = None
        job.completed_at = None
        job.created_at = None

        result = _job_to_dict(job)
        assert result["customer_name"] == "John Doe"
        assert result["pickup_postcode"] == "BN1 8YJ"
        assert result["departure_time"] == "08:00"
        assert result["crew_size"] == 2
        assert result["status"] == "scheduled"


class TestFeedbackToDict:
    def test_serialises_feedback(self):
        """Feedback is serialised to dict."""
        fb = MagicMock()
        fb.id = uuid.uuid4()
        fb.job_id = uuid.uuid4()
        fb.driver_name = "Mike"
        fb.constraint_type = "height"
        fb.reported_severity = "RED"
        fb.latitude = 51.0
        fb.longitude = -0.1
        fb.description = "Bridge too low"
        fb.actual_measurement = 3.2
        fb.road_condition = "good"
        fb.access_difficulty = "hard"
        fb.parking_available = False
        fb.parking_notes = "No space"
        fb.recommendations = "Use smaller vehicle"
        fb.overall_rating = 3
        fb.verified = False
        fb.created_at = None

        result = _feedback_to_dict(fb)
        assert result["driver_name"] == "Mike"
        assert result["constraint_type"] == "height"
        assert result["actual_measurement"] == 3.2
        assert result["overall_rating"] == 3


class TestJobCreateRequest:
    def test_minimal_request(self):
        req = JobCreateRequest(
            customer_name="John",
            pickup_postcode="BN1 8YJ",
            destination_postcode="RH12 3PQ",
        )
        assert req.customer_name == "John"
        assert req.crew_size == 2

    def test_full_request(self):
        req = JobCreateRequest(
            customer_name="John",
            pickup_postcode="BN1 8YJ",
            destination_postcode="RH12 3PQ",
            customer_email="john@example.com",
            vehicle_class="box_truck_7t",
            crew_size=3,
        )
        assert req.vehicle_class == "box_truck_7t"
        assert req.crew_size == 3


class TestJobUpdateRequest:
    def test_partial_update(self):
        req = JobUpdateRequest(status="completed")
        assert req.status == "completed"
        assert req.customer_name is None


class TestFeedbackCreateRequest:
    def test_minimal_feedback(self):
        req = FeedbackCreateRequest(driver_name="Mike")
        assert req.driver_name == "Mike"
        assert req.constraint_type is None

    def test_full_feedback(self):
        req = FeedbackCreateRequest(
            driver_name="Mike",
            constraint_type="height",
            reported_severity="RED",
            latitude=51.0,
            longitude=-0.1,
            description="Bridge too low for truck",
            actual_measurement=3.2,
            overall_rating=2,
        )
        assert req.actual_measurement == 3.2
        assert req.overall_rating == 2
