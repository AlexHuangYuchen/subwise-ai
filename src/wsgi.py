"""WSGI entry point for Podman deployment."""
from app import app, init_db

init_db()
