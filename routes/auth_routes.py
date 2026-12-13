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

"""Authentication routes for login, token refresh, and user management."""

from sanic import Blueprint
from sanic.response import json
import asyncio
from auth import generate_token, verify_token, authenticate_user, current_account, ROLE_ADMIN, ROLE_ENGINEER, ROLE_READONLY
from rate_limiter import rate_limit
from input_validation import validate_email, ValidationError
from logging_config import get_logger
from audit_log import log_auth_attempt, log_audit_event, EVENT_AUTH_TOKEN_REFRESH, CATEGORY_AUTHENTICATION, SEVERITY_INFO
import jwt

auth_routes = Blueprint("auth_routes")
logger = get_logger()


def get_client_ip(request):
    """Extract client IP from request, considering proxies."""
    from rate_limiter import client_ip
    return client_ip(request)


@auth_routes.post("/login")
@rate_limit(max_requests=10, window_seconds=60)  # per client address, failed or not
async def login(request):
    """
    Authenticate user and return JWT tokens.
    
    Request body:
        {
            "email": "user@example.com",
            "password": "<password>"
        }
    
    Response:
        {
            "access_token": "...",
            "refresh_token": "...",
            "token_type": "Bearer",
            "expires_in": 28800,
            "user": {
                "email": "user@example.com",
                "role": "engineer",
                "name": "Test Engineer"
            }
        }
    """
    try:
        data = request.json
        
        # Validate inputs
        try:
            email = validate_email(data.get("email"))
            # The password is checked exactly as typed: type and length only.
            password = data.get("password")
            if not isinstance(password, str) or not password:
                raise ValidationError("password is required")
            if not 6 <= len(password) <= 100:
                raise ValidationError("password must be 6 to 100 characters")
        except ValidationError as e:
            return json({"error": str(e)}, status=400)
        
        # Authenticate user
        # Hashing is slow by design; keep it off the event loop.
        # run_in_executor, not asyncio.to_thread: the README supports Python 3.8.
        user = await asyncio.get_running_loop().run_in_executor(None, authenticate_user, email, password)
        source_ip = get_client_ip(request)
        
        if not user:
            logger.warning(f"Failed login attempt for: {email}")
            # Log failed auth attempt
            log_auth_attempt(email, success=False, source_ip=source_ip, 
                           error_message="Invalid credentials")
            return json({
                "error": "Authentication failed",
                "message": "Invalid email or password"
            }, status=401)
        
        # Generate tokens
        access_token = generate_token(user["email"], user["role"], token_type="access")
        refresh_token = generate_token(user["email"], user["role"], token_type="refresh")
        
        logger.info(f"User logged in: {user['email']} (role: {user['role']})")
        
        # Log successful auth attempt
        log_auth_attempt(email, success=True, source_ip=source_ip)
        
        return json({
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "Bearer",
            "expires_in": 28800,  # 8 hours in seconds
            "user": {
                "email": user["email"],
                "role": user["role"],
                "name": user["name"]
            }
        }, status=200)
    
    except Exception as e:
        logger.error(f"Login error: {str(e)}", exc_info=True)
        return json({"error": "Internal server error"}, status=500)


@auth_routes.post("/refresh")
async def refresh_token_endpoint(request):
    """
    Refresh access token using refresh token.
    
    Request body:
        {
            "refresh_token": "..."
        }
    
    Response:
        {
            "access_token": "...",
            "token_type": "Bearer",
            "expires_in": 28800
        }
    """
    try:
        data = request.json
        refresh_token = data.get("refresh_token")
        
        if not refresh_token:
            return json({"error": "refresh_token is required"}, status=400)
        
        # Verify refresh token
        try:
            payload = verify_token(refresh_token)
        except jwt.ExpiredSignatureError:
            return json({
                "error": "Refresh token expired",
                "message": "Please login again"
            }, status=401)
        except jwt.InvalidTokenError:
            return json({
                "error": "Invalid refresh token"
            }, status=401)
        
        # Check token type
        if payload.get("type") != "refresh":
            return json({
                "error": "Invalid token type",
                "message": "Refresh token required"
            }, status=400)
        
        # Issue the token for the account as it is now, not as the old
        # token remembers it: removed accounts get nothing.
        email = payload.get("email")
        account = current_account(email)
        if account is None:
            return json({
                "error": "Account not found",
                "message": "Please login again"
            }, status=401)
        role = account["role"]
        access_token = generate_token(email, role, token_type="access")
        
        logger.info(f"Token refreshed for: {email}")
        
        # Log token refresh
        source_ip = get_client_ip(request)
        log_audit_event(
            event_type=EVENT_AUTH_TOKEN_REFRESH,
            event_category=CATEGORY_AUTHENTICATION,
            action=f"Access token refreshed for {email}",
            user_email=email,
            user_role=role,
            endpoint="/refresh",
            http_method="POST",
            source_ip=source_ip,
            success=True,
            status_code=200,
            severity=SEVERITY_INFO
        )
        
        return json({
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": 28800
        }, status=200)
    
    except Exception as e:
        logger.error(f"Token refresh error: {str(e)}", exc_info=True)
        return json({"error": "Internal server error"}, status=500)


@auth_routes.get("/auth/verify")
async def verify_token_endpoint(request):
    """
    Verify if current token is valid.
    Useful for checking auth status on frontend.
    
    Headers:
        Authorization: Bearer <token>
    
    Response:
        {
            "valid": true,
            "user": {
                "email": "user@example.com",
                "role": "engineer"
            },
            "expires_at": "2026-02-07T20:30:00Z"
        }
    """
    try:
        auth_header = request.headers.get("Authorization")
        if not auth_header:
            return json({"valid": False, "error": "No token provided"}, status=401)
        
        # Extract token
        parts = auth_header.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1]
        else:
            token = auth_header
        
        # Verify token
        try:
            payload = verify_token(token)
        except jwt.ExpiredSignatureError:
            return json({"valid": False, "error": "Token expired"}, status=401)
        except jwt.InvalidTokenError:
            return json({"valid": False, "error": "Invalid token"}, status=401)
        
        # Return token info
        return json({
            "valid": True,
            "user": {
                "email": payload.get("email"),
                "role": payload.get("role")
            },
            "expires_at": payload.get("exp"),
            "token_type": payload.get("type")
        }, status=200)
    
    except Exception as e:
        logger.error(f"Token verification error: {str(e)}", exc_info=True)
        return json({"error": "Internal server error"}, status=500)


@auth_routes.get("/auth/roles")
async def get_roles(request):
    """
    Get available user roles.
    Public endpoint - no authentication required.
    
    Response:
        {
            "roles": [
                {"name": "admin", "level": 2, "description": "Full system access"},
                {"name": "engineer", "level": 1, "description": "Allocate and manage own devices"},
                {"name": "readonly", "level": 0, "description": "View-only access"}
            ]
        }
    """
    return json({
        "roles": [
            {
                "name": ROLE_ADMIN,
                "level": 2,
                "description": "Full system access - manage all devices, users, and system settings"
            },
            {
                "name": ROLE_ENGINEER,
                "level": 1,
                "description": "Allocate and manage devices, run tests, standard operations"
            },
            {
                "name": ROLE_READONLY,
                "level": 0,
                "description": "View-only access - cannot allocate or modify devices"
            }
        ]
    }, status=200)
