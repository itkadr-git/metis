# Fix Grok catalog export

Production catalog discovery fails with `AttributeError` because `grok_onboarding` calls `app.modules.model_sources.grok.list_grok_models`, while that symbol exists only in `app.core.clients.grok`. Export the existing bounded client function and its model-info type through the serving module, with a regression at the public catalog/sync boundary.
