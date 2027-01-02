"""T8: send one alert and the 4 MCP tool definitions to the LLM, and print which tool it wants to call."""

import json
import os

import anyio
from dotenv import load_dotenv
from mcp import Client
from openai import OpenAI

from oncall.config import DATA_DIR
from oncall.mcp_server import build_server
from oncall.search.factory import make_backend

# 1. Load ONCALL_LLM_BASE_URL, ONCALL_LLM_API_KEY, ONCALL_MODEL from .env (python-dotenv)
load_dotenv()
base_url = os.getenv("ONCALL_LLM_BASE_URL")
api_key = os.getenv("ONCALL_LLM_API_KEY")
model = os.getenv("ONCALL_MODEL")

# 2. Create an OpenAI client using that base URL and key
client = OpenAI(base_url=base_url, api_key=api_key)

# 3. Build the MCP server with the Elasticsearch backend, and open an in-memory MCP Client on it
#    (mcp.Client is async: put the steps in `async def main()` and run it with anyio.run(main))
async def main() -> None:
    backend = make_backend("es")
    server = build_server(backend, DATA_DIR / "tickets.jsonl")

    async with Client(server, raise_exceptions=True) as mcp_client:
# 4. List the server's tools and convert each one to the OpenAI tool format:
#    {"type": "function", "function": {"name": ..., "description": ..., "parameters": <the tool's input schema>}}
        listed = await mcp_client.list_tools()
        tools = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                },
            }
            for tool in listed.tools
        ]

# 5. Build the messages:
#    system: "You are an on-call engineer. Investigate the alert using the tools. Start with the alerting service's logs."
#    user:   the alert for INC-1053: "search-svc 429 responses spiking", service search-svc, alert time 2026-10-10T18:40:00Z
        messages = [
            {
                "role": "system",
                "content": "You are an on-call engineer. Investigate the alert using the tools. Start with the alerting service's logs.",
            },
            {
                "role": "user",
                "content": (
                    "INC-1053: search-svc 429 responses spiking "
                    "(service: search-svc, alert time: 2026-10-10T18:40:00Z)"
                ),
            },
        ]

# 6. Call chat.completions.create once with the model, messages and tools
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=tools,
        )

# 7. If the model asked for tool calls, print each one's name and arguments; otherwise print its text reply
        message = response.choices[0].message
        if message.tool_calls:
            for tool_call in message.tool_calls:
                arguments = json.loads(tool_call.function.arguments)
                print(tool_call.function.name)
                print(json.dumps(arguments, indent=2))
        else:
            print(message.content)

# 8. Print the token usage (input and output tokens)
        if response.usage is not None:
            print(f"Input tokens: {response.usage.prompt_tokens}")
            print(f"Output tokens: {response.usage.completion_tokens}")


if __name__ == "__main__":
    anyio.run(main)