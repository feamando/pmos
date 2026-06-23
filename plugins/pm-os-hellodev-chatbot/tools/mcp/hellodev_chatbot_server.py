#!/usr/bin/env python3
"""
PM-OS HelloDev Chatbot MCP Server

Thin MCP wrapper over the HelloFresh chatbot-service REST API.
Provides Claude Code with direct access to customer data, orders,
subscriptions, deliveries, menus, and the global chatbot conversation.

Environment variables:
    CHATBOT_SERVICE_URL: Base URL (default: staging)
    CHATBOT_SERVICE_API_KEY: API key for authKey-secured endpoints
    CHATBOT_SERVICE_ENV: "staging" or "production" (default: staging)

Usage:
    python hellodev_chatbot_server.py              # Run as MCP server (stdio)
    python hellodev_chatbot_server.py --cli <tool> # CLI mode for testing
"""

import argparse
import json
import logging
import os
import sys
import uuid
from typing import Any, Optional

try:
    import requests
except ImportError:
    print("ERROR: requests library required. Install: pip install requests", file=sys.stderr)
    sys.exit(1)

try:
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import Tool, TextContent
    MCP_AVAILABLE = True
except ImportError:
    MCP_AVAILABLE = False

logger = logging.getLogger(__name__)

# --- Configuration ---

STAGING_URL = "https://chatbot-service.staging-k8s.hellofresh.io"
PRODUCTION_URL = "https://chatbot-service.live-k8s.hellofresh.io"


def get_base_url() -> str:
    env = os.getenv("CHATBOT_SERVICE_ENV", "staging")
    custom = os.getenv("CHATBOT_SERVICE_URL")
    if custom:
        return custom.rstrip("/")
    return PRODUCTION_URL if env == "production" else STAGING_URL


def get_api_key() -> str:
    return os.getenv("CHATBOT_SERVICE_API_KEY", "")


def get_customer_token() -> str:
    return os.getenv("CHATBOT_SERVICE_CUSTOMER_TOKEN", "")


# --- API Client ---

class ChatbotServiceClient:
    """Thin client for the chatbot-service REST API."""

    def __init__(self):
        self.base_url = get_base_url()
        self.api_key = get_api_key()
        self.customer_token = get_customer_token()

    def _headers_apikey(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def _headers_customer(self) -> dict:
        return {"Authorization": f"Bearer {self.customer_token}", "Content-Type": "application/json"}

    def _get(self, path: str, params: dict = None, auth: str = "apikey") -> dict:
        headers = self._headers_apikey() if auth == "apikey" else self._headers_customer()
        resp = requests.get(f"{self.base_url}{path}", headers=headers, params=params, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path: str, body: dict = None, auth: str = "apikey") -> dict:
        headers = self._headers_apikey() if auth == "apikey" else self._headers_customer()
        resp = requests.post(f"{self.base_url}{path}", headers=headers, json=body, timeout=30)
        resp.raise_for_status()
        return resp.json()

    # --- Customer endpoints (require customer token) ---

    def get_customer_info(self) -> dict:
        return self._get("/customers/me/info", auth="customer")

    def get_customer_orders(self, order_ids: str = "") -> list:
        params = {"order_ids": order_ids} if order_ids else None
        return self._get("/customers/me/orders", params=params, auth="customer")

    def get_customer_subscriptions(self) -> list:
        return self._get("/customers/me/subscriptions", auth="customer")

    def get_customer_upcoming_deliveries(self, limit: int = 10) -> list:
        return self._get("/customers/me/upcoming-deliveries", params={"limit": limit}, auth="customer")

    def get_customer_past_deliveries(self) -> list:
        return self._get("/customers/me/past-deliveries", auth="customer")

    def get_customer_tracking(self) -> list:
        return self._get("/customers/me/tracking", auth="customer")

    def get_customer_menu(self, subscription_id: str, week: str = "", locale: str = "") -> dict:
        params = {"subscription_id": subscription_id}
        if week:
            params["week"] = week
        if locale:
            params["locale"] = locale
        return self._get("/customers/me/menu", params=params, auth="customer")

    # --- Global chatbot endpoints (require API key) ---

    def start_conversation(self, message: str, market: str = "us", locale: str = "en-US") -> dict:
        conversation_id = str(uuid.uuid4())
        body = {"message": message, "market": market, "locale": locale}
        return self._post(f"/global-chatbot/conversation/{conversation_id}", body=body)

    def send_message(self, conversation_id: str, message: str) -> dict:
        body = {"message": message}
        return self._post(f"/global-chatbot/conversation/{conversation_id}/message", body=body)

    def get_banner(self, market: str = "us", locale: str = "en-US") -> dict:
        return self._get("/global-chatbot/banner", params={"market": market, "locale": locale})

    # --- General endpoints ---

    def check_delivery_availability(self, postcode: str, market: str = "us") -> dict:
        return self._get("/check-delivery-availability", params={"postcode": postcode, "market": market})

    def get_markets(self) -> list:
        return self._get("/markets")

    def health_check(self) -> dict:
        resp = requests.get(f"{self.base_url}/status", timeout=10)
        return {"status": resp.status_code, "healthy": resp.status_code == 200}


# --- MCP Tool Definitions ---

TOOLS = [
    {
        "name": "hellodev_health",
        "description": "Check chatbot-service health status",
        "parameters": {},
    },
    {
        "name": "hellodev_customer_info",
        "description": "Get customer profile information (name, email, subscription status, market)",
        "parameters": {},
    },
    {
        "name": "hellodev_customer_orders",
        "description": "Get customer order history. Optionally filter by order IDs.",
        "parameters": {
            "order_ids": {"type": "string", "description": "Comma-separated order IDs (optional)"},
        },
    },
    {
        "name": "hellodev_customer_subscriptions",
        "description": "Get all customer subscriptions (plan type, status, cadence, pricing)",
        "parameters": {},
    },
    {
        "name": "hellodev_upcoming_deliveries",
        "description": "Get upcoming deliveries for the customer (next 10 weeks by default)",
        "parameters": {
            "limit": {"type": "integer", "description": "Max deliveries to return (1-20, default 10)"},
        },
    },
    {
        "name": "hellodev_past_deliveries",
        "description": "Get past delivery history for the customer",
        "parameters": {},
    },
    {
        "name": "hellodev_tracking",
        "description": "Get delivery tracking info (past 7 days to next 5 days)",
        "parameters": {},
    },
    {
        "name": "hellodev_menu",
        "description": "Get available meal menu for a customer's subscription and week",
        "parameters": {
            "subscription_id": {"type": "string", "description": "Subscription ID (required)"},
            "week": {"type": "string", "description": "Week in YYYY-WXX format (optional, defaults to next week)"},
            "locale": {"type": "string", "description": "Locale e.g. en-US (optional)"},
        },
    },
    {
        "name": "hellodev_chat",
        "description": "Send a message to the HelloFresh global chatbot and get a response",
        "parameters": {
            "message": {"type": "string", "description": "Message to send to the chatbot"},
            "conversation_id": {"type": "string", "description": "Existing conversation ID (optional, creates new if empty)"},
            "market": {"type": "string", "description": "Market code (default: us)"},
        },
    },
    {
        "name": "hellodev_delivery_availability",
        "description": "Check if delivery is available for a given postcode",
        "parameters": {
            "postcode": {"type": "string", "description": "Postal/zip code to check"},
            "market": {"type": "string", "description": "Market code (default: us)"},
        },
    },
]


# --- Tool Execution ---

def execute_tool(tool_name: str, args: dict) -> str:
    client = ChatbotServiceClient()

    try:
        if tool_name == "hellodev_health":
            result = client.health_check()
        elif tool_name == "hellodev_customer_info":
            result = client.get_customer_info()
        elif tool_name == "hellodev_customer_orders":
            result = client.get_customer_orders(args.get("order_ids", ""))
        elif tool_name == "hellodev_customer_subscriptions":
            result = client.get_customer_subscriptions()
        elif tool_name == "hellodev_upcoming_deliveries":
            result = client.get_customer_upcoming_deliveries(args.get("limit", 10))
        elif tool_name == "hellodev_past_deliveries":
            result = client.get_customer_past_deliveries()
        elif tool_name == "hellodev_tracking":
            result = client.get_customer_tracking()
        elif tool_name == "hellodev_menu":
            sub_id = args.get("subscription_id", "")
            if not sub_id:
                return json.dumps({"error": "subscription_id is required"})
            result = client.get_customer_menu(sub_id, args.get("week", ""), args.get("locale", ""))
        elif tool_name == "hellodev_chat":
            message = args.get("message", "")
            if not message:
                return json.dumps({"error": "message is required"})
            conv_id = args.get("conversation_id", "")
            if conv_id:
                result = client.send_message(conv_id, message)
            else:
                result = client.start_conversation(message, args.get("market", "us"))
        elif tool_name == "hellodev_delivery_availability":
            postcode = args.get("postcode", "")
            if not postcode:
                return json.dumps({"error": "postcode is required"})
            result = client.check_delivery_availability(postcode, args.get("market", "us"))
        else:
            return json.dumps({"error": f"Unknown tool: {tool_name}"})

        return json.dumps(result, indent=2, default=str)

    except requests.HTTPError as e:
        return json.dumps({"error": f"API error: {e.response.status_code} {e.response.text[:200]}"})
    except requests.ConnectionError:
        return json.dumps({"error": f"Cannot connect to {client.base_url}. Check VPN/network."})
    except Exception as e:
        return json.dumps({"error": str(e)})


# --- MCP Server ---

def run_mcp_server():
    if not MCP_AVAILABLE:
        print("ERROR: mcp library not installed. Install: pip install 'mcp>=0.1.0'", file=sys.stderr)
        sys.exit(1)

    server = Server("hellodev-chatbot")

    @server.list_tools()
    async def list_tools():
        return [
            Tool(
                name=t["name"],
                description=t["description"],
                inputSchema={
                    "type": "object",
                    "properties": t.get("parameters", {}),
                },
            )
            for t in TOOLS
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict):
        result = execute_tool(name, arguments)
        return [TextContent(type="text", text=result)]

    import asyncio
    asyncio.run(stdio_server(server))


# --- CLI Mode ---

def run_cli(tool_name: str, args_str: str = ""):
    args = {}
    if args_str:
        try:
            args = json.loads(args_str)
        except json.JSONDecodeError:
            for part in args_str.split(","):
                if "=" in part:
                    k, v = part.split("=", 1)
                    args[k.strip()] = v.strip()

    result = execute_tool(tool_name, args)
    print(result)


# --- Entry Point ---

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HelloDev Chatbot MCP Server")
    parser.add_argument("--cli", metavar="TOOL", help="Run a tool in CLI mode")
    parser.add_argument("--args", default="", help="Tool arguments (JSON or key=value,key=value)")
    parser.add_argument("--list", action="store_true", help="List available tools")

    parsed = parser.parse_args()

    if parsed.list:
        print("Available tools:")
        for t in TOOLS:
            print(f"  {t['name']:35s} {t['description']}")
        sys.exit(0)

    if parsed.cli:
        run_cli(parsed.cli, parsed.args)
    else:
        run_mcp_server()
