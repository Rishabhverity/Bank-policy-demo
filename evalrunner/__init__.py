"""BankPolicy evaluation runner: runs evaluation frameworks on datasets from the app.

A separate service so the heavy evaluation libraries (and Node.js, for promptfoo)
never enter the application image. It never calls a model directly: every judge call
goes to the app's metered /api/v1/llm endpoint with the job's token.
"""
