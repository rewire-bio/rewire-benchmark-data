"""A schema file: the tables a run should fill from a set of papers, and nothing else about the field.

The pipeline's stages up to `structure` state what a paper prints. A schema says which of it to
keep and in what shape: each table of the schema is a kind of record, each field of a table is
one thing a record holds, with a description a reader can decide by. The schema is the only place
a field of science enters the `rows` stage: the prompt (kb/pipeline/agent/fit.md) and the code
name none.

    {
     "name": "enzyme-kinetics",
     "description": "Kinetic parameters of enzymes measured in the paper.",
     "tables": {
      "measurement": {
       "description": "One measured parameter set of one enzyme on one substrate.",
       "fields": {
        "enzyme": {"type": "name", "description": "...", "required": true},
        "km": {"type": "number", "description": "..."}
       }
      }
     }
    }

Field types: `number` (a printed number, kept as printed), `name` (the name of a thing that other
rows and other papers may name too; the database view gives each distinct name one entity),
`text` (anything else printed) and `category` (one of the field's `values`).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

NAME = r"^[a-z][a-z0-9_]*$"
FieldType = Literal["number", "name", "text", "category"]
RESERVED = frozenset({"row_id", "work_id", "source_table"})
ADDED = ("_entity", "_number", "_spread")


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SchemaField(Closed):
    type: FieldType = "text"
    description: str
    required: bool = False  # every record should have it: the reader is asked again before leaving it out
    values: list[str] = []  # the allowed values of a category
    entity: str = ""  # for a name: the kind of thing named, when two fields name the same kind; else the field's name

    @model_validator(mode="after")
    def _values(self) -> SchemaField:
        if (self.type == "category") != bool(self.values):
            raise ValueError("a category field lists its values, and only a category does")
        if self.entity and self.type != "name":
            raise ValueError("only a name field has an entity")
        return self


class SchemaTable(Closed):
    description: str
    fields: dict[str, SchemaField] = Field(min_length=1)

    @model_validator(mode="after")
    def _names(self) -> SchemaTable:
        bad = [name for name in self.fields if not re.match(NAME, name)]
        if bad:
            raise ValueError(f"field names are lower-case words joined by _: {', '.join(bad)}")
        # the columns the database view adds beside the fields (kb/pipeline/database.py)
        taken = RESERVED | {f"{name}{part}" for name in self.fields for part in ADDED}
        clash = [name for name in self.fields if name in taken]
        if clash:
            raise ValueError(
                f"field names the database view uses for its own columns: {', '.join(clash)} "
                f"({', '.join(sorted(RESERVED))}, and a field's name followed by {', '.join(ADDED)})"
            )
        return self


class Schema(Closed):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    description: str
    tables: dict[str, SchemaTable] = Field(min_length=1)

    @model_validator(mode="after")
    def _names(self) -> Schema:
        bad = [name for name in self.tables if not re.match(NAME, name)]
        if bad:
            raise ValueError(f"table names are lower-case words joined by _: {', '.join(bad)}")
        return self

    def listing(self) -> str:
        """The schema as a session reads it."""
        lines = [f"Schema: {self.name}. {self.description}"]
        for name, table in self.tables.items():
            lines += ["", f"Table `{name}`: {table.description}"]
            for field, spec in table.fields.items():
                kind = f"one of {', '.join(spec.values)}" if spec.values else spec.type
                need = ", required" if spec.required else ""
                lines.append(f"- {field} ({kind}{need}): {spec.description}")
        return "\n".join(lines)


def load(path: Path) -> tuple[Schema, str]:
    """A schema file and the sha256 of its bytes, which is part of the `rows` stage's version."""
    data = Path(path).read_bytes()
    return Schema.model_validate(json.loads(data)), hashlib.sha256(data).hexdigest()
