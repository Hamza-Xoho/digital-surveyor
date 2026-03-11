# =============================================================================
# crud package — backward-compatible re-export hub
# =============================================================================
# This __init__.py re-exports every function that was previously available from
# the monolithic crud.py file.  All existing imports like:
#
#     from app.crud import create_user, authenticate
#     from app import crud;  crud.create_user(...)
#
# continue to work unchanged.
#
# The actual definitions are now split into focused domain modules:
#   - users.py          — create_user, update_user, authenticate, etc.
#   - assessments.py    — assessment + saved location operations
#   - vehicles.py       — vehicle profile operations
#   - routes.py         — route + route leg operations
#   - questionnaires.py — questionnaire operations
#   - jobs.py           — job + driver feedback operations
# =============================================================================

from app.crud.users import (  # noqa: F401
    DUMMY_HASH,
    authenticate,
    create_user,
    get_user_by_email,
    update_user,
)

from app.crud.assessments import (  # noqa: F401
    create_assessment,
    create_saved_location,
    delete_saved_location,
    get_assessment,
    get_saved_location,
    list_assessments,
    list_saved_locations,
    update_assessment_notes,
    update_saved_location,
)

from app.crud.vehicles import (  # noqa: F401
    create_vehicle_profile,
    delete_vehicle_profile,
    get_vehicle_profile,
    list_vehicle_profiles,
)

from app.crud.routes import (  # noqa: F401
    create_route,
    create_route_leg,
    delete_route,
    get_route,
    list_routes,
)

from app.crud.questionnaires import (  # noqa: F401
    create_questionnaire,
    get_questionnaire,
    get_questionnaire_by_token,
    list_questionnaires,
    submit_questionnaire_response,
)

from app.crud.jobs import (  # noqa: F401
    create_driver_feedback,
    create_job,
    delete_job,
    get_driver_feedback,
    get_job,
    list_driver_feedback,
    list_jobs,
    update_job,
)
