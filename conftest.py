import sys
from pathlib import Path

# Make extractor_service/ and pipeline/ importable from tests
sys.path.insert(0, str(Path(__file__).parent / "extractor_service"))
sys.path.insert(0, str(Path(__file__).parent / "pipeline"))
