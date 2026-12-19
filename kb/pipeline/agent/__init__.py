"""Model steps run as agents in the Claude Agent SDK harness, beside the fixed-prompt steps.

`harness.py` runs one agent task (Claude, or another model through OpenRouter's Anthropic-format
endpoint) with in-process tools, a spend cap and an answer cache. `metric.py` is the first task: the
metric step of kb/linking/link_metric.py, with tools to search the paper's own text. `cli.py` scores
it on the same questions as the fixed-prompt step.
"""
