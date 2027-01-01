#****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file
# * the following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# * http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#****************************************************************************

"""Routes that show and load the setup file (see setup_file.py)."""

from sanic import Blueprint
from sanic.response import json, text

from audit_log import CATEGORY_ADMIN_OPERATION, log_audit_event
from auth import ROLE_ADMIN, get_user_from_request, require_auth
from input_validation import ValidationError
from logging_config import get_logger
from models import SessionLocal
from rate_limiter import client_ip, rate_limit, user_email_identifier
from setup_file import SetupError, current_setup, load_setup, told

setup_routes = Blueprint("setup_routes")
logger = get_logger()


def note(request, event, action, details=None):
    """Record a change to the setup in the audit log."""
    user = get_user_from_request(request) or {}
    log_audit_event(event_type=event, event_category=CATEGORY_ADMIN_OPERATION, action=action,
                    user_email=user.get("email"), user_role=user.get("role"), endpoint=request.path,
                    http_method=request.method, source_ip=client_ip(request), status_code=200, details=details)


@setup_routes.get("/setup")
@require_auth(ROLE_ADMIN)
@rate_limit(max_requests=60, window_seconds=60, identifier_fn=user_email_identifier)
async def show_setup(request):
    """The setup now, as a YAML file that loads it again."""
    session = SessionLocal()
    try:
        return text(current_setup(session), content_type="application/yaml; charset=utf-8")
    finally:
        session.close()


@setup_routes.post("/setup")
@require_auth(ROLE_ADMIN)
@rate_limit(max_requests=30, window_seconds=60, identifier_fn=user_email_identifier)
async def change_setup(request):
    """Load a setup, or with "apply": false only say what it would change."""
    session = SessionLocal()
    try:
        data = request.json
        if not isinstance(data, dict) or "setup" not in data or not isinstance(data.get("apply", False), bool):
            return json({"error": "setup is required, and apply must be true or false"}, status=400)
        apply = data.get("apply", False)
        changes = load_setup(session, data["setup"])
        if apply:
            session.commit()
            note(request, "setup_load", f"Loaded a setup: {len(changes)} changes",
                 {"changes": [told(change) for change in changes][:500]})
        else:
            session.rollback()
        return json({"applied": apply, "changes": changes}, status=200)
    except SetupError as e:
        return json({"error": "The setup was not loaded", "problems": e.problems}, status=400)
    except ValidationError as e:
        return json({"error": str(e)}, status=400)
    except Exception as e:
        session.rollback()
        logger.error(f"Setup error: {e}", exc_info=True)
        return json({"error": "Internal server error"}, status=500)
    finally:
        session.close()
