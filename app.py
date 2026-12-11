"""Host entrypoint. Vercel loads the module-level FastAPI app named app."""

from good_otter.api.app import create_app

app = create_app()
