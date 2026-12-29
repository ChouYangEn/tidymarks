from flask import Flask

from . import db
from .config import Config


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    if config:
        app.config.update(config)
    app.json.ensure_ascii = False

    db.init_app(app)
    from .schema_store import ensure_schema
    ensure_schema(app.config["SCHEMA_PATH"], app.config.get("SCHEMA_EXAMPLE_PATH"))

    from .blueprints import clusters, importer, jobs, schema, settings, table
    app.register_blueprint(table.bp)
    app.register_blueprint(importer.bp)
    app.register_blueprint(schema.bp)
    app.register_blueprint(jobs.bp)
    app.register_blueprint(clusters.bp)
    app.register_blueprint(settings.bp)
    from .blueprints import exporter; app.register_blueprint(exporter.bp)
    from .blueprints import launcher; app.register_blueprint(launcher.bp)
    from .blueprints import history, rules
    app.register_blueprint(rules.bp)
    app.register_blueprint(history.bp)
    return app
