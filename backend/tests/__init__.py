from app.core.config import Settings

# Tests never read a developer's backend/.env. This package imports before conftest.py, so this
# runs before anything calls get_settings().
Settings.model_config["env_file"] = None
