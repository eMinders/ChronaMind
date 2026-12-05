"""This file contains the graph schema for the application."""

from typing import Annotated

from langgraph.graph.message import add_messages
from pydantic import (
    BaseModel,
    Field,
)


class GraphState(BaseModel):
    """State definition for the LangGraph Agent/Workflow."""

    messages: Annotated[list, add_messages] = Field(
        default_factory=list, description="The messages in the conversation"
    )
    submission_digest: str | None = Field(
        default=None, description="Identity of the last chat submission or interrupt answer"
    )
    long_term_memory: str = Field(default="", description="The long term memory of the conversation")
