import logging
import subprocess

logger = logging.getLogger(__name__)


def send_heartbeat(command, check, timeout=30):
    if command:
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            logger.warning("%s heartbeat delivery failed", check)
