class ToolError(Exception):
    """Business-rule refusal. The message is shown to the model verbatim so it
    can relay the problem or ask the owner for confirmation."""
