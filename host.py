import asyncio
import os
from contextlib import AsyncExitStack
from typing import Any

import httpx

from anthropic import Anthropic
from client import MCPClient
from dotenv import load_dotenv

load_dotenv()

# Upper bound on model calls per query, so a model that keeps calling tools cannot loop forever.
DEFAULT_MAX_AGENT_STEPS = 10


def read_max_agent_steps() -> int:
    """Read MAX_AGENT_STEPS from the environment, falling back to the default."""
    raw = os.getenv("MAX_AGENT_STEPS", "")
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_AGENT_STEPS
    return value if value > 0 else DEFAULT_MAX_AGENT_STEPS


class ChatHost:
    def __init__(self):
        self.mcp_clients: list[MCPClient] = [MCPClient("./weather_USA.py"), MCPClient("./weather_Israel.py")]
        self.tool_clients: dict[str, tuple[MCPClient, str]] = {}
        self.clients_connected = False
        self.exit_stack = AsyncExitStack()
        # SSL_VERIFY=false is only for networks that intercept TLS (e.g. a filtering proxy).
        verify = os.getenv("SSL_VERIFY", "true").lower() != "false"
        self.anthropic = Anthropic(http_client=httpx.Client(verify=verify))
        self.max_agent_steps = read_max_agent_steps()

    async def connect_mcp_clients(self):
        """Connect all configured MCP clients once."""
        if self.clients_connected:
            return

        for client in self.mcp_clients:
            if client.session is None:
                await client.connect_to_server()

        if not self.mcp_clients:
            raise RuntimeError("No MCP clients are connected")

        self.clients_connected = True

    async def get_available_tools(self) -> list[dict[str, Any]]:
        """Collect tools from all MCP clients and map them back to their owner."""
        await self.connect_mcp_clients()
        self.tool_clients = {}
        available_tools: list[dict[str, Any]] = []

        for client in self.mcp_clients:
            if client.session is None:
                print(f"Warning: MCP client {client.client_name} is not connected, skipping")
                continue

            try:
                response = await client.session.list_tools()
                for tool in response.tools:
                    exposed_name = f"{client.client_name}__{tool.name}"
                    if exposed_name in self.tool_clients:
                        raise RuntimeError(f"Duplicate tool name detected: {exposed_name}")

                    self.tool_clients[exposed_name] = (client, tool.name)
                    available_tools.append(
                        {
                            "name": exposed_name,
                            "description": f"[{client.client_name}] {tool.description}",
                            "input_schema": tool.inputSchema,
                        }
                    )
            except Exception as e:
                print(f"Warning: Failed to get tools from {client.client_name}: {str(e)}")
                continue

        if not available_tools:
            raise RuntimeError("No tools available from any MCP client")

        return available_tools


    async def run_tool(self, tool_name: str, tool_args: dict[str, Any], tool_use_id: str) -> dict[str, Any]:
        """Call one tool and build its tool_result block.

        Failures are returned to the model as an error result instead of being raised,
        so the model can correct its call or explain the problem to the user.
        """
        def error_result(message: str) -> dict[str, Any]:
            return {
                "type": "tool_result",
                "tool_use_id": tool_use_id,
                "content": message,
                "is_error": True,
            }

        if tool_name not in self.tool_clients:
            return error_result(f"Unknown tool: {tool_name}")

        client, original_tool_name = self.tool_clients[tool_name]
        if client.session is None:
            return error_result(f"MCP server {client.client_name} is not connected")

        try:
            result = await client.session.call_tool(original_tool_name, tool_args)
        except Exception as e:
            # Include the exception type: some errors (e.g. TimeoutError) have an empty message.
            detail = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            return error_result(f"Tool {tool_name} failed: {detail}")

        return {
            "type": "tool_result",
            "tool_use_id": tool_use_id,
            "content": result.content,
            "is_error": bool(result.isError),
        }

    async def process_query(self, query: str) -> str:
        """Process a query using Claude and available tools"""
        messages = [{"role": "user", "content": query}]
        available_tools = await self.get_available_tools()
        final_text = []

        for _ in range(self.max_agent_steps):
            response = self.anthropic.messages.create(
                model="claude-haiku-4-5",
                max_tokens=1000,
                messages=messages,
                tools=available_tools
            )

            assistant_message_content = []
            tool_results = []
            saw_tool_use = False

            for content in response.content:
                assistant_message_content.append(content)

                if content.type == 'text':
                    final_text.append(content.text)
                    continue

                if content.type != 'tool_use':
                    continue

                saw_tool_use = True
                tool_name = content.name
                tool_args = content.input

                final_text.append(f"[Calling tool {tool_name} with args {tool_args}]")
                tool_result = await self.run_tool(tool_name, tool_args, content.id)
                if tool_result["is_error"] and isinstance(tool_result["content"], str):
                    final_text.append(f"[Tool error: {tool_result['content']}]")
                tool_results.append(tool_result)

            messages.append({
                "role": "assistant",
                "content": assistant_message_content
            })

            if not saw_tool_use:
                return "\n".join(final_text)

            messages.append({
                "role": "user",
                "content": tool_results
            })

        final_text.append(
            f"[Stopped after {self.max_agent_steps} steps without a final answer. "
            "Try a more specific question, or raise MAX_AGENT_STEPS.]"
        )
        return "\n".join(final_text)
    
    async def chat_loop(self):
        """Run an interactive chat loop"""
        print("\nMCP Client Started!")
        print("Type your queries or 'quit' to exit.")
        
        while True:
            try:
                query = input("\nQuery: ").strip()
                
                if query.lower() == 'quit':
                    break
                
                response = await self.process_query(query)
                print("\n" + response)
                
            except Exception as e:
                print(f"\nchat_loop Error: {str(e)}")
                
    async def cleanup(self):
        """Clean up resources"""
        for client in reversed(self.mcp_clients):
            await client.cleanup()
        await self.exit_stack.aclose()
        
        
async def main():
    host = ChatHost()
    try:
        await host.chat_loop()
    finally:
        await host.cleanup()
        
if __name__ == "__main__":
    asyncio.run(main())
