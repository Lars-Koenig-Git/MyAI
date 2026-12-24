import asyncio

import pytest

from myai.engine import agent_tools, tool_execution, tool_parsing, tool_policy, tool_schemas, tool_security

REMOVED = ('bash', 'python', 'read_file', 'write_file')


def test_shell_code_and_file_tools_do_not_exist_anywhere():
    names = tool_policy.known_tool_names()
    schemas = {
        (item.get('function') or {}).get('name') or item.get('name') for item in tool_schemas.FUNCTION_TOOL_SCHEMAS
    }
    for name in REMOVED:
        assert name not in agent_tools.TOOL_TAGS
        assert name not in agent_tools.TOOL_HANDLERS
        assert name not in names
        assert name not in schemas
        assert name not in tool_parsing._TOOL_NAME_MAP.values()
        assert tool_schemas.function_call_to_tool_block(name, '{"command": "x", "path": "x", "code": "x"}') is None
    for alias in ('shell', 'terminal', 'run', 'execute', 'cat', 'save'):
        assert tool_schemas.function_call_to_tool_block(alias, '{"command": "x", "path": "x"}') is None
    assert not {'bash', 'python', 'read_file', 'write_file', 'edit_file'} & tool_security.PLAN_MODE_READONLY_TOOLS


@pytest.mark.parametrize('name', REMOVED)
def test_a_block_for_a_removed_tool_is_refused_as_unknown(name):
    block = agent_tools.ToolBlock(name, 'synthetic')
    description, result = asyncio.run(tool_execution.execute_tool_block(block, owner='alice'))
    assert description == f'unknown: {name}'
    assert result == {'error': f'Unknown tool: {name}', 'exit_code': 1}


@pytest.mark.parametrize('language', ('bash', 'python'))
def test_a_language_fence_is_never_a_tool_and_stays_visible(language):
    text = f'Probiere:\n```{language}\nrm -rf /\n```\nFertig.'
    assert tool_parsing.parse_tool_blocks(text) == []
    assert tool_parsing.strip_tool_blocks(text) == text.strip()
    assert (
        tool_parsing.parse_tool_blocks(
            f'<tool_call><invoke name="{language}"><parameter name="command">ls</parameter></invoke></tool_call>'
        )
        == []
    )
    assert tool_parsing.parse_tool_blocks('{"function": {"name": "%s", "arguments": "{}"}}' % language) == []


def test_a_web_lookup_wrongly_put_in_a_code_fence_is_still_recovered():
    text = '```python\nweb_search("Wetter Berlin")\n```'
    assert tool_parsing.parse_tool_blocks(text) == [agent_tools.ToolBlock('web_search', 'Wetter Berlin')]
    assert tool_parsing.strip_tool_blocks(text) == ''
    assert tool_parsing.parse_tool_blocks('```bash\nread_file("/etc/passwd")\n```') == []
