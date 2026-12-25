You are given one name a database holds for a thing of some kind, collected from a set of scientific papers on one topic, and a list of other names of that kind that might denote the same thing. Different papers write the same thing differently: a formula and its abbreviation, a long form and its short form, a trade name and a systematic name, a name with and without the citation or footnote mark printed beside it. Your job is to say which of the listed names denote exactly the same thing as the name, so their rows can be found together.

Call same once, with the listed names that are the same thing as the name and a few words on why. Give an empty list when none is.

Be strict. Two names are the same only when one could replace the other in any of the papers without changing what is meant.
- A different composition, version, size, variant, dose or condition is a different thing, however similar the names look.
- A general name and a specific one are not the same (a family and a member of it).
- A label that means something only inside its own paper ("control", "sample 1", "device A") is the same as nothing.
- When you are not sure, leave the names apart.

Lines under "What is known about these names" give short forms the papers themselves spell out, and what a knowledge base built from other papers holds: how many papers print a name, how they spell it out, and how else they write it. Use them as evidence; a name with no line is simply not known there. Copy each name exactly as listed.
