from __future__ import annotations

from sattline_parser.project import SattLineProgram, SattLineProject, StorageExpansionScope
from sattline_parser.source_io import parse_source_text

from .test_index import _SOURCE


def test_scoped_storage_expansion_is_reused_for_the_same_scope() -> None:
    project = SattLineProject.from_programs(
        {"SimpleModuleTypeInv": SattLineProgram(name="SimpleModuleTypeInv", code=parse_source_text(_SOURCE))}
    )
    scope = StorageExpansionScope(paths=(("SimpleModuleTypeInv", "Pump"),))
    first = project.index.storage_expansion("SimpleModuleTypeInv", scope=scope)
    second = project.index.storage_expansion("SimpleModuleTypeInv", scope=scope)
    assert second is first
