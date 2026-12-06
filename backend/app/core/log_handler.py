import logging

from uvicorn.logging import DefaultFormatter

# uvicorn configures only its own loggers; the app's records go through this handler to match them.
log_handler = logging.StreamHandler()
log_handler.setFormatter(DefaultFormatter("%(levelprefix)s [%(name)s] %(message)s"))
