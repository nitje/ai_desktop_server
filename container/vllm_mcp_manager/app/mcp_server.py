from mcp.server import MCPServer

from .service import execute_tool


mcp = MCPServer("vLLM MCP Manager")


@mcp.tool()
async def analyze_image(image: str) -> str:
    """Describe one PNG, JPEG or WebP image. Pass base64 or a data:image base64 URI."""
    return await execute_tool("analyze_image", {"image": image})


@mcp.tool()
async def compare_images(first_image: str, second_image: str) -> str:
    """Compare two images and suggest visible improvements."""
    return await execute_tool("compare_images", {"first_image": first_image, "second_image": second_image})


@mcp.tool()
async def analyze_ui(image: str) -> str:
    """Analyze visible layout, color and spacing in a UI screenshot."""
    return await execute_tool("analyze_ui", {"image": image})


@mcp.tool()
async def extract_text(image: str) -> str:
    """Transcribe text visible in an image; model-based OCR can be imperfect."""
    return await execute_tool("extract_text", {"image": image})


@mcp.tool()
async def identify_components(image: str) -> str:
    """Identify visible buttons, menus, fields and other UI components."""
    return await execute_tool("identify_components", {"image": image})


@mcp.tool()
async def ask_vision(image: str, question: str) -> str:
    """Ask a specific question about an image."""
    return await execute_tool("ask_vision", {"image": image, "question": question})


@mcp.tool()
async def review_code(code: str, language: str = "") -> str:
    """Review source code without executing it."""
    return await execute_tool("review_code", {"code": code, "language": language})


@mcp.tool()
async def analyze_error(error: str, context: str = "") -> str:
    """Explain an error message and suggest diagnostic steps."""
    return await execute_tool("analyze_error", {"error": error, "context": context})


@mcp.tool()
async def suggest_css(image: str, goal: str = "") -> str:
    """Suggest CSS changes from a screenshot without assuming DOM details."""
    return await execute_tool("suggest_css", {"image": image, "goal": goal})


@mcp.tool()
async def compare_ui(reference_image: str, implementation_image: str) -> str:
    """Compare a reference UI screenshot with an implementation screenshot."""
    return await execute_tool("compare_ui", {"reference_image": reference_image, "implementation_image": implementation_image})


@mcp.tool()
async def check_accessibility(image: str) -> str:
    """Inspect visible accessibility issues only; DOM and ARIA are not checked."""
    return await execute_tool("check_accessibility", {"image": image})


@mcp.tool()
async def get_model_info() -> str:
    """Return the selected model's information from the vLLM /models endpoint."""
    return await execute_tool("get_model_info")


@mcp.tool()
async def test_connection() -> str:
    """Check whether the configured vLLM /models endpoint responds."""
    return await execute_tool("test_connection")

