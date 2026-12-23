"""WSGI entry point for Podman deployment (one Gunicorn worker, so one scheduler)."""
from app import app, init_db
import reminder_scheduler

init_db()
reminder_scheduler.start()
