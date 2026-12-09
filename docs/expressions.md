# Expressions

`Property.value` and `Property.value_at_time(time, pre_expression=False)`
return the value After Effects shows, with the property's expression applied.
py_aep runs the expression in V8, in a Node subprocess, and answers the
expression's reads of comps, layers and properties from the parsed project.

```python
from py_aep import parse

app = parse("project.aep")
position = app.project.compositions[0].layers[0].transform.property("ADBE Position")
print(position.expression)  # wiggle(2, 50)
print(position.value)  # [62.750111778588604, 31.28993503185617, 0.0]
print(position.value_at_time(2.0, pre_expression=False))
```

## Requirements

Expressions need Node 22.13 or later. The `expressions` extra installs it
from the `nodejs-wheel-binaries` package.

```bash
pip install py-aep[expressions]
```

py_aep looks for Node in this order.

1. The executable named by the `PY_AEP_NODE` environment variable.
2. The `nodejs-wheel-binaries` package, when it is installed.
3. `node` on `PATH`.

`py_aep.expressions.available()` returns `True` when expressions are
evaluated. Without Node, `value` returns the value before the expression and
one warning is logged for the process.

## Time

`value` reads at the [time][py_aep.models.items.composition.CompItem.time] of
the containing composition, the playhead position the project was saved
with. A keyed property without an expression reads there too, as in After
Effects. `value_at_time()` reads at any composition time.

## Errors

When an expression fails, `value` returns the value before the expression,
sets `Property.expression_error` to the error message and logs a warning,
once per property and message. The message has no line, property or layer
before it, and its wording can differ from After Effects'.

The expression stays enabled, as reading a value does not change the
project. After Effects turns an expression off when it fails.

When py_aep itself cannot evaluate an expression, for instance one that
calls something py_aep does not model, `value` returns the value before the
expression and logs the exception with its traceback. `expression_error`
stays empty.

## Results

- A list value is a copy. Assigning to one of its items writes nothing back,
  unlike the value of a property without an expression.
- A Source Text result is a copy of the text document holding the result,
  styled as its first character.
- A path result is a new `Shape`.

## Engines and versions

The project's `expression_engine` picks the engine, JavaScript or Legacy
ExtendScript. Both run in V8, the Legacy rules applied by rewriting the
expression.

The JavaScript engine follows the After Effects version that saved the
project. A project saved by AE 2025 or later evaluates with the language of
AE 2025 and 2026, an older one with the language of AE 2022 to 2024, where
the newer built-ins are hidden. The Legacy engine gave the same results on
every version measured, AE 2018 to AE 2026.

## What is not evaluated

py_aep's own code reads values before expressions, so it does not depend on
Node.

- `aep-validate`, `aep-visualize` and the layer geometry methods
  (`AVLayer.source_point_to_comp()`, `AVLayer.comp_point_to_source()`,
  `AVLayer.source_rect_at_time()`) use values before expressions.
- An expression's own host reads do the same in two places. `sourceTime`
  ignores a Time Remap expression and `sourceRectAtTime()` measures the
  text before a Source Text expression.

Known differences from After Effects.

- ExtendScript's own regular expression engine and `toFixed` rounding are not
  reproduced, only the regular expression syntax it refuses and a few of its
  results.
- `sampleImage()` and JSON footage data are not available.
- The style a Source Text expression sets is dropped, only its text is kept.

## Sandbox and cost

Node runs with `--permission`, so an expression cannot read or write files,
start processes or workers, or reach the network. An evaluation may run for 5
seconds of JavaScript before Node is ended and the expression reported as
timed out.

One Node process serves the Python process. It starts on the first
evaluation, in about 200 ms, and an evaluation then takes about 1 ms.
