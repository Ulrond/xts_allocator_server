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

"""
JWT authentication middleware for XTS Allocator Server.
Provides token generation, validation, and role-based access control.
"""

import hashlib
import hmac
import json
import jwt
import os
from datetime import datetime, timedelta, timezone
from functools import wraps
from sanic.response import json as sanic_json
from logging_config import get_logger

logger = get_logger()

# Lazy import audit_log to avoid circular imports
_audit_log = None
def get_audit_log():
    global _audit_log
    if _audit_log is None:
        import audit_log as _al
        _audit_log = _al
    return _audit_log

# JWT configuration comes from config.py, so JWT_* settings apply.
import config as _config
from config import Config

SECRET_KEY = Config.JWT_SECRET_KEY
ALGORITHM = Config.JWT_ALGORITHM
ACCESS_TOKEN_EXPIRE_MINUTES = Config.JWT_ACCESS_TOKEN_EXPIRE_MINUTES
REFRESH_TOKEN_EXPIRE_DAYS = Config.JWT_REFRESH_TOKEN_EXPIRE_DAYS

# User roles
ROLE_ADMIN = "admin"
ROLE_ENGINEER = "engineer"
ROLE_READONLY = "readonly"

VALID_ROLES = [ROLE_ADMIN, ROLE_ENGINEER, ROLE_READONLY]


def generate_token(email: str, role: str = ROLE_ENGINEER, token_type: str = "access") -> str:
    """
    Generate JWT token for user.
    
    Args:
        email: User email
        role: User role (admin/engineer/readonly)
        token_type: Token type (access/refresh)
        
    Returns:
        Encoded JWT token
    """
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role: {role}. Must be one of {VALID_ROLES}")
    
    expires_delta = (
        timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES) 
        if token_type == "access" 
        else timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    )
    
    expire = datetime.now(timezone.utc) + expires_delta
    
    payload = {
        "email": email,
        "role": role,
        "type": token_type,
        "exp": expire,
        "iat": datetime.now(timezone.utc)
    }
    
    token = jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)
    return token


def verify_token(token: str) -> dict:
    """
    Verify and decode JWT token.
    
    Args:
        token: JWT token string
        
    Returns:
        Decoded token payload
        
    Raises:
        jwt.ExpiredSignatureError: Token expired
        jwt.InvalidTokenError: Invalid token
    """
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        logger.warning("Token expired")
        raise
    except jwt.InvalidTokenError as e:
        logger.warning(f"Invalid token: {e}")
        raise


def extract_token(request) -> str:
    """
    Extract JWT token from request header.
    
    Args:
        request: Sanic request object
        
    Returns:
        Token string or None
    """
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        return None
    
    # Support "Bearer <token>" format
    parts = auth_header.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1]
    
    # Support direct token
    return auth_header


def require_auth(required_role: str = None):
    """
    Decorator to protect routes with JWT authentication.
    
    Args:
        required_role: Minimum required role (admin > engineer > readonly)
        
    Usage:
        @require_auth()  # Any authenticated user
        @require_auth(ROLE_ENGINEER)  # Engineer or admin only
        @require_auth(ROLE_ADMIN)  # Admin only
    """
    def decorator(f):
        @wraps(f)
        async def decorated_function(request, *args, **kwargs):
            # Extract token
            token = extract_token(request)
            if not token:
                return sanic_json({
                    "error": "Authentication required",
                    "message": "Missing authorization token"
                }, status=401)
            
            # Verify token
            try:
                payload = verify_token(token)
            except jwt.ExpiredSignatureError:
                return sanic_json({
                    "error": "Token expired",
                    "message": "Please login again"
                }, status=401)
            except jwt.InvalidTokenError:
                return sanic_json({
                    "error": "Invalid token",
                    "message": "Authentication failed"
                }, status=401)
            
            # Check token type
            if payload.get("type") != "access":
                return sanic_json({
                    "error": "Invalid token type",
                    "message": "Access token required"
                }, status=401)
            
            # Check role hierarchy
            user_role = payload.get("role", ROLE_READONLY)
            if required_role:
                role_hierarchy = {
                    ROLE_READONLY: 0,
                    ROLE_ENGINEER: 1,
                    ROLE_ADMIN: 2
                }
                
                user_level = role_hierarchy.get(user_role, 0)
                required_level = role_hierarchy.get(required_role, 0)
                
                if user_level < required_level:
                    # Log unauthorized access attempt
                    audit = get_audit_log()
                    from rate_limiter import client_ip
                    source_ip = client_ip(request)
                    audit.log_unauthorized_access(
                        endpoint=request.path,
                        user_email=payload.get("email"),
                        required_role=required_role,
                        user_role=user_role,
                        source_ip=source_ip
                    )
                    
                    return sanic_json({
                        "error": "Insufficient permissions",
                        "message": f"Role '{required_role}' or higher required"
                    }, status=403)
            
            # Attach user info to request
            request.ctx.user = {
                "email": payload.get("email"),
                "role": user_role
            }

            # The login decides who is acting: a body naming another user
            # is refused unless the caller is an admin.
            claimed = claimed_emails(request)
            if user_role != ROLE_ADMIN and any(e != payload.get("email") for e in claimed):
                return sanic_json({
                    "error": "Forbidden",
                    "message": "The user in the request must be the logged-in user"
                }, status=403)
            
            # Call original function
            response = await f(request, *args, **kwargs)
            return response
        
        return decorated_function
    return decorator


def get_user_from_request(request) -> dict:
    """
    Get authenticated user info from request context.
    
    Args:
        request: Sanic request object
        
    Returns:
        User dict with email and role, or None if not authenticated
    """
    return getattr(request.ctx, "user", None)


def is_admin(request) -> bool:
    """Check if authenticated user is admin."""
    user = get_user_from_request(request)
    return user and user.get("role") == ROLE_ADMIN


def is_engineer_or_admin(request) -> bool:
    """Check if authenticated user is engineer or admin."""
    user = get_user_from_request(request)
    if not user:
        return False
    role = user.get("role")
    return role in [ROLE_ENGINEER, ROLE_ADMIN]


# Demo users exist only in development and test modes, and only when
# XTS_DEMO_PASSWORD is set: they share that one password, so none is kept
# in the code. Production reads hashed users from XTS_USERS_FILE.
DEMO_USERS = {
    "admin@example.com": {"role": ROLE_ADMIN, "name": "Admin User"},
    "engineer@example.com": {"role": ROLE_ENGINEER, "name": "Test Engineer"},
    "viewer@example.com": {"role": ROLE_READONLY, "name": "Read-Only Viewer"},
}

_PBKDF2_ITERATIONS = 600_000


def hash_password(password: str, salt: bytes = None, iterations: int = _PBKDF2_ITERATIONS) -> str:
    """Return a 'pbkdf2_sha256$<iterations>$<salt hex>$<hash hex>' string."""
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    """Check a password against a hash_password() string."""
    try:
        scheme, iterations, salt, digest = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(candidate.hex(), digest)


def demo_password() -> str:
    """The shared demo password, from XTS_DEMO_PASSWORD; empty means none."""
    return os.environ.get("XTS_DEMO_PASSWORD", "")


def demo_users_enabled() -> bool:
    """Demo users are only for development and test modes, with a password set."""
    return Config.MODE in ("development", "test") and bool(demo_password())


def load_users() -> dict:
    """Users from XTS_USERS_FILE: {email: {password_hash, role, name}}."""
    path = os.environ.get("XTS_USERS_FILE")
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            users = json.load(fh)
    except (OSError, ValueError) as e:
        logger.error(f"Cannot read users file {path}: {e}")
        return {}
    return {e: u for e, u in users.items() if isinstance(u, dict) and u.get("role") in VALID_ROLES}


def check_startup_security() -> list:
    """Problems that must stop the server starting in production mode."""
    if Config.MODE != "production":
        return []
    problems = []
    if not _config.JWT_SECRET_FROM_ENV:
        problems.append("JWT_SECRET_KEY is not set; set a secret of your own")
    if not load_users():
        problems.append("XTS_USERS_FILE names no users; production has no demo users")
    return problems


def claimed_emails(request) -> list:
    """Emails a JSON body names as the acting user ('user.email' or 'user_email')."""
    try:
        data = request.json
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    found = []
    user = data.get("user")
    if isinstance(user, dict) and user.get("email"):
        found.append(user["email"])
    if data.get("user_email"):
        found.append(data["user_email"])
    return found


def acts_for(request, email: str) -> bool:
    """True when the logged-in caller is that user, or an admin."""
    user = get_user_from_request(request) or {}
    return user.get("role") == ROLE_ADMIN or (bool(email) and user.get("email") == email)


def current_account(email: str) -> dict:
    """The account as it stands now, or None if it no longer exists:
    a refresh re-reads it, so a removed or demoted user can't keep
    minting tokens with an old role."""
    stored = load_users().get(email)
    if stored:
        return {"email": email, "role": stored["role"], "name": stored.get("name", email)}
    if demo_users_enabled() and email in DEMO_USERS:
        demo = DEMO_USERS[email]
        return {"email": email, "role": demo["role"], "name": demo["name"]}
    return None


def authenticate_user(email: str, password: str) -> dict:
    """
    Authenticate user with email/password.
    
    Args:
        email: User email
        password: User password, checked against XTS_USERS_FILE hashes or,
                  in development and test modes only, the demo users
        
    Returns:
        User dict if authenticated, None otherwise
    """
    stored = load_users().get(email)
    if stored and check_password(password, stored.get("password_hash", "")):
        return {"email": email, "role": stored["role"], "name": stored.get("name", email)}
    if demo_users_enabled():
        demo = DEMO_USERS.get(email)
        if demo and hmac.compare_digest(demo_password().encode(), password.encode()):
            return {"email": email, "role": demo["role"], "name": demo["name"]}
    return None
