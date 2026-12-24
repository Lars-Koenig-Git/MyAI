"""The model's web tools. MyAI reaches the web only through the request-bound web_access (permission,
search guard, site lists); without an approved model in this request there is no web access."""


class WebSearchTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from myai.assistant_context import WEB_DISABLED, approved_model

        if not approved_model.get():
            return {"error": WEB_DISABLED, "exit_code": 1}
        from myai.web_access import execute_search

        return await execute_search(content, ctx, include_cache_key=True)


class WebFetchTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from myai.assistant_context import WEB_DISABLED, approved_model

        if not approved_model.get():
            return {"error": WEB_DISABLED, "exit_code": 1}
        from myai.web_access import execute_fetch

        return await execute_fetch(content, ctx)
