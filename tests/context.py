"""Put the application source on sys.path (src/ locally, /app in the container)."""
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'src' if (ROOT / 'src').is_dir() else ROOT))
