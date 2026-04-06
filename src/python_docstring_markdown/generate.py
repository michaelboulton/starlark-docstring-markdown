#!/usr/bin/env python3
"""
This script crawls a Python package directory, extracts docstrings from modules,
functions, methods, and structs using the `ast` module, and stores them in the associated data classes.

Additional features:
  - For each __init__.py, if an __all__ is defined, an exports list is generated.
  - Headers have HTML anchors derived from the fully qualified names.
  - For each function/method, its signature is included with type hints (if present) and its return type.
  - Autodetects docstring formats (Google-style, NumPy-style, etc.) and reformats them into Markdown.
  - Parameter and return sections now include type information when available.
"""

from __future__ import annotations

import argparse
import ast
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import docstring_parser

logger = logging.getLogger(__name__)


# Define a protocol for documented items that have a name and fully_qualified_name.
class DocumentedItem(Protocol):
    name: str
    fully_qualified_name: str


@dataclass
class Module:
    path: Path
    # final module name (file stem)
    name: str
    # e.g. package_name.module or just package_name for __init__
    fully_qualified_name: str
    submodules: list[Module] = field(default_factory=list)
    docstring: docstring_parser.Docstring | None = None
    functions: list[Function] = field(default_factory=list)
    structs: list[Struct] = field(default_factory=list)
    exports: list[str] = field(default_factory=list)


@dataclass
class Function:
    path: Path
    name: str  # final function/method name
    fully_qualified_name: str  # e.g. foo.bar.Baz.method
    signature: str
    docstring: docstring_parser.Docstring | None = None


@dataclass
class Struct:
    """Represents a struct object created via struct(...)."""

    path: Path
    name: str  # struct variable name
    fully_qualified_name: str  # e.g. foo.bar.time
    docstring: docstring_parser.Docstring | None = None
    functions: list[Function] = field(
        default_factory=list
    )  # methods/fields of the struct


# --- Helper functions ---


def should_include(name: str, include_private: bool) -> bool:
    """
    Returns True if the given name should be included based on the value
    of include_private. Always include dunder names like __init__.
    """
    if include_private:
        return True
    # Exclude names starting with a single underscore.
    if name.startswith("_") and not (name.startswith("__") and name.endswith("__")):
        return False
    return True


def get_string_value(node: ast.AST) -> str | None:
    """Extract a string from an AST node representing a constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def build_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Construct a signature string for a function/method from its AST node."""
    args = node.args
    param_strings = []

    # Process positional arguments (with or without defaults)
    pos_args = args.args
    num_defaults = len(args.defaults)
    num_no_default = len(pos_args) - num_defaults
    for i, arg in enumerate(pos_args):
        param = arg.arg
        if arg.annotation:
            param += f": {ast.unparse(arg.annotation)}"
        if i >= num_no_default:
            default_val = args.defaults[i - num_no_default]
            param += f" = {ast.unparse(default_val)}"
        param_strings.append(param)

    # Process variable positional arguments (*args)
    if args.vararg:
        vararg = f"*{args.vararg.arg}"
        if args.vararg.annotation:
            vararg += f": {ast.unparse(args.vararg.annotation)}"
        param_strings.append(vararg)

    # Process keyword-only arguments
    for i, arg in enumerate(args.kwonlyargs):
        param = arg.arg
        if arg.annotation:
            param += f": {ast.unparse(arg.annotation)}"
        default = args.kw_defaults[i]
        if default is not None:
            param += f" = {ast.unparse(default)}"
        param_strings.append(param)

    # Process variable keyword arguments (**kwargs)
    if args.kwarg:
        kwarg = f"**{args.kwarg.arg}"
        if args.kwarg.annotation:
            kwarg += f": {ast.unparse(args.kwarg.annotation)}"
        param_strings.append(kwarg)

    params = ", ".join(param_strings)
    ret = ""
    if node.returns:
        ret = f" -> {ast.unparse(node.returns)}"
    return f"{node.name}({params}){ret}"


def parse_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    file_path: Path,
    parent: Module,
) -> Function:
    """Parse a function or method node into a Function dataclass instance."""
    signature = build_signature(node)
    raw_doc = ast.get_docstring(node)
    parsed_doc = docstring_parser.parse(raw_doc) if raw_doc else None
    fq_name = f"{parent.fully_qualified_name}.{node.name}"
    return Function(
        path=file_path,
        name=node.name,
        fully_qualified_name=fq_name,
        signature=f"def {signature}:",
        docstring=parsed_doc,
    )


def parse_module_docstring(module_ast: ast.Module) -> docstring_parser.Docstring | None:
    """Extract and parse the module docstring."""
    raw_doc = ast.get_docstring(module_ast)
    return docstring_parser.parse(raw_doc) if raw_doc else None


def parse_module_exports(module_ast: ast.Module) -> list[str]:
    """Extract __all__ exports from an __init__.py module if present."""
    exports: list[str] = []
    for node in module_ast.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    if isinstance(node.value, (ast.List, ast.Tuple)):
                        for elt in node.value.elts:
                            value = get_string_value(elt)
                            if value:
                                exports.append(value)
                    break
    return exports


def parse_module_functions(
    module_ast: ast.Module,
    module: Module,
    file_path: Path,
    include_private: bool,
) -> None:
    """Parse top-level functions in a module."""
    for node in module_ast.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not should_include(node.name, include_private):
                continue
            func = parse_function(node, file_path, parent=module)
            module.functions.append(func)


def parse_module_structs(
    module_ast: ast.Module,
    module: Module,
    file_path: Path,
    include_private: bool,
) -> None:
    """Parse struct definitions in a module.

    A struct is detected as an assignment like:
        time = struct(sleep=_time_sleep)

    The struct's docstring is the string literal following the assignment.
    The functions passed to the struct are extracted and documented as methods.
    """
    # Build a map of function names to their Function objects for lookup
    func_map = {func.name: func for func in module.functions}

    for i, node in enumerate(module_ast.body):
        # Look for assignments where the value is a call to struct(...)
        if not isinstance(node, ast.Assign):
            continue
        if len(node.targets) != 1:
            continue
        if not isinstance(node.targets[0], ast.Name):
            continue

        target_name = node.targets[0].id
        if not should_include(target_name, include_private):
            continue

        # Check if the value is a call to struct(...)
        if not isinstance(node.value, ast.Call):
            continue
        if not isinstance(node.value.func, ast.Name):
            continue
        if node.value.func.id != "struct":
            continue

        # Extract the struct's docstring (the string literal following the assignment)
        struct_doc = None
        if i + 1 < len(module_ast.body):
            next_node = module_ast.body[i + 1]
            if isinstance(next_node, ast.Expr) and isinstance(
                next_node.value, ast.Constant
            ):
                if isinstance(next_node.value.value, str):
                    struct_doc = docstring_parser.parse(next_node.value.value)

        # Extract functions passed to the struct
        struct_funcs: list[Function] = []
        for keyword in node.value.keywords:
            if not isinstance(keyword.arg, str):
                continue
            func_name = keyword.arg
            # Check if the value is a Name referencing a function
            if isinstance(keyword.value, ast.Name):
                ref_name = keyword.value.id
                if ref_name in func_map:
                    # Use the referenced function's docstring
                    ref_func = func_map[ref_name]
                    # Create a new Function with the struct's fully qualified name
                    fq_name = f"{module.fully_qualified_name}.{target_name}.{func_name}"
                    # Replace the function name in the signature with the struct method name
                    signature = ref_func.signature.replace(
                        f"def {ref_name}(", f"def {func_name}(", 1
                    )
                    struct_func = Function(
                        path=file_path,
                        name=func_name,
                        fully_qualified_name=fq_name,
                        signature=signature,
                        docstring=ref_func.docstring,
                    )
                    struct_funcs.append(struct_func)

        fq_name = f"{module.fully_qualified_name}.{target_name}"
        struct = Struct(
            path=file_path,
            name=target_name,
            fully_qualified_name=fq_name,
            docstring=struct_doc,
            functions=struct_funcs,
        )
        module.structs.append(struct)


def parse_module_submodules(
    module: Module,
    file_path: Path,
    include_private: bool,
    extensions: set[str],
    processed_files: set[Path],
) -> None:
    """Parse submodules of a module (subdirectories with __init__.py and standalone files)."""
    for entry in file_path.parent.iterdir():
        init_py = entry / "__init__.py"
        init_pyi = entry / "__init__.pyi"
        if init_py.is_file() or init_pyi.is_file():
            init_file = init_py if init_py.is_file() else init_pyi
            if init_file not in processed_files:
                processed_files.add(init_file)
                submodule = parse_module(
                    init_file,
                    f"{module.fully_qualified_name}.{entry.name}",
                    include_private,
                    extensions,
                )
                module.submodules.append(submodule)
        elif entry.suffix in extensions and entry.stem != "__init__":
            if (
                not include_private
                and entry.name.startswith("_")
                and not entry.name.startswith("__")
            ):
                continue
            if entry not in processed_files:
                processed_files.add(entry)
                submodule = parse_module(
                    entry,
                    f"{module.fully_qualified_name}",
                    include_private,
                    extensions,
                )
                module.submodules.append(submodule)


def parse_module(
    file_path: Path,
    fully_qualified_name: str,
    include_private: bool,
    extensions: set[str] | None = None,
    processed_files: set[Path] | None = None,
) -> Module:
    """Parse a single module file into a Module dataclass instance."""
    if extensions is None:
        extensions = {".py", ".pyi"}
    if processed_files is None:
        processed_files = set()
    with file_path.open("r", encoding="utf8") as f:
        source = f.read()
    module_ast = ast.parse(source, filename=str(file_path))
    mod_name = file_path.stem
    if mod_name != "__init__":
        fully_qualified_name = f"{fully_qualified_name}.{mod_name}"
    module = Module(
        path=file_path,
        name=mod_name,
        fully_qualified_name=fully_qualified_name,
        docstring=parse_module_docstring(module_ast),
        functions=[],
        structs=[],
        exports=[],
    )
    parse_module_functions(module_ast, module, file_path, include_private)
    parse_module_structs(module_ast, module, file_path, include_private)
    if mod_name == "__init__":
        module.exports = parse_module_exports(module_ast)
        parse_module_submodules(
            module, file_path, include_private, extensions, processed_files
        )
    return module


def crawl_modules(
    package_path: Path,
    include_private: bool = False,
    extensions: set[str] | None = None,
) -> list[Module]:
    """Recursively crawl the package directory, parsing each file with matching extension as a Module.

    If include_private is False, items (functions, submodules)
    whose names start with a single underscore (but not dunder names like __init__)
    are excluded.
    """
    if extensions is None:
        extensions = {".py", ".pyi"}
    pkg_name = package_path.name
    modules: list[Module] = []
    processed_files: set[Path] = set()

    for ext in extensions:
        for file_path in sorted(package_path.glob(f"*{ext}")):
            if (
                not include_private
                and file_path.stem.startswith("_")
                and not file_path.stem.startswith("__")
            ):
                continue
            logger.info(f"Parsing {file_path}")
            module = parse_module(
                file_path, pkg_name, include_private, extensions, processed_files
            )
            modules.append(module)

    logger.info(f"Parsed {len(modules)} modules from {package_path}")

    # Add all submodules to the list
    all_modules: list[Module] = []
    while modules:
        module = modules.pop()
        all_modules.append(module)
        modules.extend(module.submodules)

    # Sort modules by fully_qualified_name
    all_modules.sort(key=lambda m: m.fully_qualified_name)

    return all_modules


# --- Renderer Classes ---


_MARKDOWN_CHARACTERS_TO_ESCAPE = set(r"\`*_{}[]<>()#+.!|")


# From https://stackoverflow.com/questions/68699165/how-to-escape-texts-for-formatting-in-python
def escaped_markdown(text: str) -> str:
    return "".join(
        f"\\{character}" if character in _MARKDOWN_CHARACTERS_TO_ESCAPE else character
        for character in text.strip()
    )


class MarkdownRenderer:
    def render(self, modules: list[Module], output_path: Path | None = None) -> None:
        """
        Render the given modules as Markdown. If output_path is None or '-', output to stdout.
        If output_path is a directory, each module gets its own file; otherwise, all modules go into one file.
        """
        is_one_file = (
            output_path is None or output_path.is_file() or output_path.suffix != ""
        )
        lines = []
        lines.append("# Modules")
        lines.append("")
        lines.append("## Table of Contents")
        lines.append("")
        for module in modules:
            link = self.link(module, is_in_file=is_one_file)
            lines.append(
                f"- 🅼 [{escaped_markdown(module.fully_qualified_name)}]({link})"
            )
        lines.append("")

        if is_one_file:
            # Render all modules
            for module in modules:
                lines.extend(self.render_module(module, is_one_file=is_one_file))
            lines.append("")
            output = "\n".join(lines)
            if output_path is None:
                print(output)
            else:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(output, encoding="utf8")
        elif output_path is not None:
            # If the output path has no suffix, treat it as a directory.
            output_path.mkdir(parents=True, exist_ok=True)
            for module in modules:
                file_name = self.link(module, is_in_file=is_one_file)
                module_lines = self.render_module(module, is_one_file=is_one_file)
                module_lines.append("")
                module_output = "\n".join(module_lines)
                file_path = output_path / file_name
                file_path.write_text(module_output, encoding="utf8")
            # Write the index file table of contents linking to each module
            lines.append("")
            (output_path / "index.md").write_text("\n".join(lines), encoding="utf8")

    def render_module(
        self, module: Module, level: int = 2, is_one_file: bool = True
    ) -> list[str]:
        """
        Render a module section that includes the module's signature (if any), its docstring details,
        and a table of contents linking to its functions, structs, exports, and submodules.
        """
        lines: list[str] = []
        header_prefix = "#" * level
        # Module header with an HTML anchor.
        lines.append(f'<a name="{self.anchor(module.fully_qualified_name)}"></a>')
        lines.append(
            f"{header_prefix} 🅼 {escaped_markdown(module.fully_qualified_name)}"
        )
        lines.append("")

        # Render module docstring details if available.
        if module.docstring:
            lines.extend(self.render_docstring(module.docstring))
            lines.append("")

        # Second-level table of contents for this module.
        if module.functions:
            lines.append("- **Functions:**")
            for func in module.functions:
                if func.name.startswith("_"):
                    continue
                lines.append(
                    "  " * 1
                    + f"- 🅵 [{escaped_markdown(func.name)}]({self.link(module, func)})"
                )
        if module.structs:
            lines.append("- **Structs:**")
            for struct in module.structs:
                lines.append(
                    "  " * 1
                    + f"- 🆂 [{escaped_markdown(struct.name)}]({self.link(module, struct)})"
                )
        if module.exports:
            lines.append(
                f"- **[Exports](#{self.anchor(module.fully_qualified_name)}-exports)**"
            )

        if module.functions or module.structs or module.exports:
            lines.append("")

        # Detailed sections.
        if module.functions:
            lines.append(f"{header_prefix}# Functions")
            lines.append("")
            for func in module.functions:
                if func.name.startswith("_"):
                    continue
                lines.extend(self.render_function(func, level=level + 1))
            lines.append("")
        if module.structs:
            lines.append(f"{header_prefix}# Structs")
            lines.append("")
            for struct in module.structs:
                lines.extend(self.render_struct(struct, level=level + 1))
            lines.append("")
        if module.exports:
            lines.append(
                f'<a name="{self.anchor(module.fully_qualified_name)}-exports"></a>'
            )
            lines.append(f"{header_prefix}# Exports")
            lines.append("")
            for exp in module.exports:
                # Hack since we have the fqn for a module as a string
                fqn = f"{module.fully_qualified_name}.{exp}"
                link = f"#{self.anchor(fqn)}" if is_one_file else f"{fqn}.md"
                lines.append(f"- 🅼 [`{exp}`]({link})")
            lines.append("")
        lines.pop()
        return lines

    def render_struct(self, struct: Struct, level: int) -> list[str]:
        """
        Render detailed documentation for a struct including its docstring details
        and its methods (functions).
        """
        lines: list[str] = []
        header_prefix = "#" * level
        lines.append(f'<a name="{self.anchor(struct.name)}"></a>')
        lines.append(f"{header_prefix} 🆂 {escaped_markdown(struct.name)}")
        lines.append("")
        if struct.docstring:
            lines.extend(self.render_docstring(struct.docstring))
            lines.append("")

        logger.info(f"Rendering struct {struct.fully_qualified_name}")
        if struct.functions:
            lines.append("**Methods:**")
            lines.append("")
            for func in struct.functions:
                lines.extend(self.render_function(func, level=level + 1))
            lines.append("")
        lines.pop()
        return lines

    def render_function(self, func: Function, level: int) -> list[str]:
        """
        Render detailed documentation for a function/method including its signature and
        docstring details (parameters, returns, raises, etc.).
        """
        lines: list[str] = []
        header_prefix = "#" * level
        lines.append(f'<a name="{self.anchor(func.fully_qualified_name)}"></a>')
        lines.append(f"{header_prefix} 🅵 {escaped_markdown(func.fully_qualified_name)}")
        lines.append("")
        lines.append("```python")
        lines.append(func.signature)
        lines.append("```")
        lines.append("")
        if func.docstring:
            lines.extend(self.render_docstring(func.docstring))
            lines.append("")
        lines.pop()
        return lines

    def render_docstring(
        self, doc: docstring_parser.Docstring, indent: int = 0
    ) -> list[str]:
        """
        Render detailed docstring information including description, parameters,
        returns, raises, and attributes. An indent level can be provided for nested output.
        """
        indent_str = "  " * indent
        lines: list[str] = []
        if doc.short_description:
            lines.append(f"{indent_str}{escaped_markdown(doc.short_description)}")
            lines.append("")
        if doc.long_description:
            lines.append(f"{indent_str}{escaped_markdown(doc.long_description)}")
            lines.append("")
        if doc.params:
            lines.append(f"{indent_str}**Parameters:**")
            lines.append("")
            for param in doc.params:
                line = f"{indent_str}- **{param.arg_name}**"
                if param.type_name:
                    line += f" (`{param.type_name}`)"
                if param.default:
                    line += f" (default: `{param.default}`)"
                if param.description:
                    line += f": {escaped_markdown(param.description)}"
                lines.append(line)
            lines.append("")
        if doc.attrs:
            lines.append(f"{indent_str}**Attributes:**")
            lines.append("")
            for attr in doc.attrs:
                line = f"{indent_str}- **{attr.arg_name}**"
                if attr.type_name:
                    line += f" (`{attr.type_name}`)"
                if attr.description:
                    line += f": {escaped_markdown(attr.description)}"
                lines.append(line)
            lines.append("")
        if doc.returns:
            lines.append(f"{indent_str}**Returns:**")
            lines.append("")
            ret_line = ""
            if doc.returns.type_name:
                ret_line += f"`{doc.returns.type_name}`: "
            if doc.returns.description:
                ret_line += f"{escaped_markdown(doc.returns.description)}"
            else:
                # Trim the trailing colon if no description is provided.
                ret_line = ret_line[:-2]
            lines.append(f"{indent_str}- {ret_line}")
            lines.append("")
        if doc.examples:
            lines.append(f"{indent_str}**Examples:**")
            lines.append("")
            for e in doc.examples:
                lines.append("```python")
                lines.append(f"{e.description}")
                lines.append("```")
                lines.append("")
        if doc.raises:
            lines.append(f"{indent_str}**Raises:**")
            lines.append("")
            for raise_item in doc.raises:
                raise_line = f"{indent_str}- **{raise_item.type_name}**: "
                if raise_item.description:
                    raise_line += f"{escaped_markdown(raise_item.description)}"
                else:
                    raise_line = raise_line[:-2]
                lines.append(raise_line)
            lines.append("")
        lines.pop()
        return lines

    def anchor(self, fq_name: str) -> str:
        """
        Generate a sanitized anchor from a fully qualified name.
        This implementation replaces dots with hyphens.
        """
        return fq_name.replace(".", "-")

    def link(
        self,
        module: Module,
        item: DocumentedItem | None = None,
        is_in_file: bool = True,
    ) -> str:
        """
        Generate a link to a fully qualified name.
        """
        match (item, is_in_file):
            case (None, True):
                return f"#{self.anchor(module.fully_qualified_name)}"
            case (None, False):
                return f"{module.fully_qualified_name}.md"
            case (item, True):
                return f"#{self.anchor(item.fully_qualified_name)}"
            case (item, False):
                return f"{module.fully_qualified_name}.md#{self.anchor(item.fully_qualified_name)}"


# --- Main function ---


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(
        description="Crawl a Python package and extract docstrings into Markdown."
    )
    parser.add_argument("package_path", help="Path to the Python package directory")
    parser.add_argument(
        "output_path",
        help="Path to write the Markdown file(s)"
        "Can be a directory or a single file. If a directory, each module will get its own file.",
    )
    parser.add_argument(
        "--include-private",
        action="store_true",
        help="Include private functions (names starting with '_')",
    )
    parser.add_argument(
        "--extensions",
        nargs="+",
        default=[".py", ".pyi"],
        help="File extensions to process (default: .py .pyi)",
    )
    args = parser.parse_args()
    package_dir = Path(args.package_path)

    if not package_dir.is_dir():
        print(f"Error: {package_dir} is not a directory.")
        return

    extensions = set(args.extensions)
    modules = crawl_modules(
        package_dir, include_private=args.include_private, extensions=extensions
    )
    renderer = MarkdownRenderer()

    output_path = Path(args.output_path)
    renderer.render(modules, output_path)


if __name__ == "__main__":
    main()
