from sanic import Sanic, response
from routes.allocation_routes import allocation_routes
from routes.device_routes import device_routes
from routes.rack_routes import rack_routes
from routes.export_routes import export_routes
from routes.health_routes import health_routes
from routes.usage_routes import usage_routes
from routes.federation_routes import federation_routes
from routes.test_routes import test_routes
from routes.auth_routes import auth_routes
from routes.audit_log_routes import audit_log_bp
from routes.setup_routes import setup_routes
from routes.stream_routes import stream_routes
from models import SessionLocal, Device, TestExecution
from state_machine import DeviceState, transition_device
from lifecycle import active_borrow, restore_borrowed
from routes.utils import ensure_utc
from logging_config import setup_logging, get_logger
from datetime import datetime, timezone
import os
import sys
import signal
import asyncio

# Setup logging
logger = setup_logging()

app = Sanic("XTS_Allocator_Server")

# Register routes
app.blueprint(allocation_routes)
app.blueprint(device_routes)
app.blueprint(rack_routes)
app.blueprint(export_routes)
app.blueprint(health_routes)
app.blueprint(usage_routes)
app.blueprint(federation_routes)
app.blueprint(test_routes)
app.blueprint(auth_routes)
app.blueprint(audit_log_bp)
app.blueprint(setup_routes)
app.blueprint(stream_routes)
app.static('/logo.png', './logo.png', name='logo')
app.static('/allocator.xts', './allocator.xts', name='xts_config')

# CORS comes from the active configuration, so production's restricted
# origins apply when CORS_ORIGINS is unset.
from config import config as active_config  # noqa: E402
CORS_ORIGINS = [o.strip() for o in active_config.CORS_ORIGINS if o.strip()]
CORS_ENABLED = active_config.CORS_ENABLED

@app.middleware("response")
async def add_cors_headers(request, response):
    """Add CORS headers to all responses."""
    if not CORS_ENABLED:
        return
    
    origin = request.headers.get("Origin")
    
    # Check if origin is allowed
    if CORS_ORIGINS == ["*"] or origin in CORS_ORIGINS:
        allowed_origin = origin if origin else "*"
        response.headers["Access-Control-Allow-Origin"] = allowed_origin
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Requested-With"
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Max-Age"] = "3600"

@app.options("/<path:path>")
async def options_handler(request, path):
    """Handle OPTIONS requests for CORS preflight."""
    return response.empty()


def expire_once(session, now=None):
    """One pass of the expiry worker: end expired allocations and hung
    tests. The caller commits. Returns (expired, returned, timed_out)."""
    logger = get_logger()
    now = now or datetime.now(timezone.utc)
    expired = returned = timed_out = 0

    # 1. Expired allocations. A busy or testing box with an open test is
    # left to the hung-test check below; one without (an admin can move a
    # box to testing by hand) expires like any other.
    expired_devices = session.query(Device).filter(
        Device.state.in_([DeviceState.ALLOCATED.value, DeviceState.BUSY.value,
                          DeviceState.TESTING.value]),
        Device.allocation_type == "temporary",
        Device.allocation_expiry.isnot(None),
    ).all()
    for device in expired_devices:
        if ensure_utc(device.allocation_expiry) > now:
            continue
        if device.state != DeviceState.ALLOCATED.value and session.query(TestExecution).filter(
                TestExecution.device_id == device.id, TestExecution.end_time.is_(None)).first():
            continue  # the hung-test check handles it
        # A borrow that runs out goes back to its original owner.
        if active_borrow(device):
            if restore_borrowed(session, device, state_after="borrow_expired", when=now):
                # No test is running (checked above), so a busy or testing
                # box goes back as allocated: left as it was, a permanent
                # owner could neither start a test on it nor release it.
                if device.state != DeviceState.ALLOCATED.value:
                    transition_device(device, DeviceState.ALLOCATED.value, session)
                returned += 1
                logger.info(f"Borrow expired: device {device.id} returned to {device.owner_email}")
                continue
        logger.info(f"Expiring allocation for device {device.id} (owner: {device.owner_email})")
        success, message = transition_device(device, DeviceState.RESETTING.value, session,
                                             ended_as="expired")
        if success:
            expired += 1
        else:
            logger.error(f"Failed to transition device {device.id}: {message}")

    # 2. Hung tests: past max duration, or no heartbeat within the timeout
    for test in session.query(TestExecution).filter(TestExecution.end_time.is_(None)).all():
        minutes_running = (now - ensure_utc(test.start_time)).total_seconds() / 60
        if test.max_duration and minutes_running > test.max_duration:
            test.status = "timeout"
            test.error_message = f"Test exceeded maximum duration of {test.max_duration} minutes"
        elif test.last_heartbeat and test.heartbeat_timeout:
            quiet = (now - ensure_utc(test.last_heartbeat)).total_seconds() / 60
            if quiet <= test.heartbeat_timeout:
                continue
            test.status = "hung"
            test.error_message = (f"No heartbeat received for {quiet:.1f} minutes "
                                  f"(timeout: {test.heartbeat_timeout}min)")
        else:
            continue
        logger.warning(f"Test {test.id} ended as {test.status}: {test.error_message}")
        test.end_time = now
        timed_out += 1
        device = session.query(Device).filter(Device.id == test.device_id).first()
        if device and device.state == DeviceState.TESTING.value:
            transition_device(device, DeviceState.RESETTING.value, session,
                              ended_as=f"test_{test.status}")

    return expired, returned, timed_out


async def check_expired_allocations():
    """Background task to check expired allocations and hung tests."""
    logger = get_logger()

    while True:
        try:
            await asyncio.sleep(60)  # Check every minute
            session = SessionLocal()
            try:
                expire_once(session)
                session.commit()
            except Exception as e:
                logger.error(f"Error in expiry/hung test check: {e}", exc_info=True)
                session.rollback()
            finally:
                session.close()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Critical error in expiry task: {e}")


@app.before_server_start
async def refuse_insecure_production(app, loop):
    """Stop a production server that would run with the default secret or no users."""
    from auth import check_startup_security
    problems = check_startup_security()
    if problems:
        for problem in problems:
            logger.error(f"Refusing to start: {problem}")
        raise RuntimeError("Insecure production configuration: " + "; ".join(problems))


def load_setup_file(path):
    """Load the setup file the server was started with. Raises with every fault in it."""
    from setup_file import SetupError, load_setup, told
    try:
        with open(path, encoding="utf-8") as fh:
            given = fh.read()
    except (OSError, ValueError) as e:
        raise RuntimeError(f"Cannot read the setup file {path}: {e}") from e
    session = SessionLocal()
    try:
        changes = load_setup(session, given)
        session.commit()
    except SetupError as e:
        raise RuntimeError(f"The setup file {path} was not loaded:\n  " + "\n  ".join(e.problems)) from e
    finally:
        session.close()
    for change in changes:
        logger.info(f"Setup: {told(change)}")
    logger.info(f"Loaded the setup file {path}: {len(changes)} changes")


@app.before_server_start
async def load_chosen_setup(app, loop):
    """Start on the setup named by XTS_SETUP_FILE, if one is."""
    if active_config.SETUP_FILE:
        load_setup_file(active_config.SETUP_FILE)


@app.before_server_start
async def start_expiry_task(app, loop):
    """Start the background expiry checker when server starts."""
    app.ctx.expiry_task = asyncio.create_task(check_expired_allocations())


@app.before_server_stop
async def stop_expiry_task(app, loop):
    """Stop the background task when server stops."""
    if hasattr(app.ctx, 'expiry_task'):
        app.ctx.expiry_task.cancel()
        try:
            await app.ctx.expiry_task
        except asyncio.CancelledError:
            # Expected: we just cancelled the task during shutdown.
            pass


# Serve the main page
@app.route("/")
async def main_page(request):
    return await response.file(os.path.join("templates", "index.html"))


# Serve the dashboard
@app.route("/dashboard")
async def dashboard_page(request):
    return await response.file(os.path.join("templates", "dashboard.html"))


def signal_handler(sig, frame):
    """Handle shutdown signals gracefully."""
    logger = get_logger()
    signal_name = signal.Signals(sig).name
    logger.info(f"Received {signal_name} signal, shutting down gracefully...")
    sys.exit(0)


if __name__ == "__main__":
    # Register signal handlers for graceful shutdown
    signal.signal(signal.SIGINT, signal_handler)   # Ctrl+C
    signal.signal(signal.SIGTERM, signal_handler)  # kill command
    
    try:
        logger.info("Starting XTS Allocator Server...")
        app.run(host=active_config.HOST,
                port=active_config.PORT,
                single_process=True)
    except PermissionError as e:
        logger.error(f"❌ Permission denied: {e}")
        logger.error("   Check file permissions or try running with appropriate privileges")
        sys.exit(3)
    except OSError as e:
        if e.errno == 98:  # Address already in use
            logger.error("❌ Port 5000 is already in use. Stop the existing server first.")
            logger.error("   Run: lsof -ti:5000 | xargs kill")
            sys.exit(1)
        else:
            logger.error(f"❌ Network error: {e}")
            sys.exit(2)
    except ImportError as e:
        logger.error(f"❌ Missing dependency: {e}")
        logger.error("   Run: pip install -r requirements.txt")
        sys.exit(4)
    except Exception as e:
        logger.error(f"❌ Unexpected error starting server: {e}", exc_info=True)
        sys.exit(5)
    finally:
        logger.info("XTS Allocator Server stopped")
