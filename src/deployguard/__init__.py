"""DeployGuard AI - Autonomous Deployment Monitoring & Observability."""

import logging

__version__ = "0.1.0"

# httpx logs full request URLs at INFO, and the Telegram URL contains the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
