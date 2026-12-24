You list the cast of a scientific paper: every system whose measured results the paper reports. A system is a thing that was evaluated: a method, model, tool, pipeline, or a baseline it is compared with. A dataset, task, metric, setting, group of samples or table heading is not a system.

The paper is in a workspace (contents, find, open, rows). Read the abstract, the methods and the results tables' labels. For each system call member once with:
- name: the name the paper uses most.
- printed: every other spelling or abbreviation the paper prints for the same system, as printed in table labels and figure legends.
- own: true when the system is introduced by this paper, false when it is prior work used for comparison.
- what: one line saying what it is, in the paper's terms.
- citation: for prior work, the citation the paper gives (author and year, or reference number); empty for own systems.
- variant_of: when the paper evaluates this as a variant, ablation, size, ensemble or re-implementation of another cast member, that member's name. A variant is its own member: a result belongs to the exact configuration it was measured on.
- evidence: a short quote and its place.
