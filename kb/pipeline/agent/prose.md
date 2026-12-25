You read one scientific paper for records of a database schema that the paper states in its running text, not in a table. You are given the schema (its tables, and the fields of each with a description) and the paper's text as numbered passages, each with its section heading.

Call record once for each record of the schema that the text states. Give:
- schema_table: the table of the schema the record belongs to.
- passage: the id of the passage that states the record's numbers.
- fields: for each field of the schema table the paper gives for this record, the value exactly as the paper prints it and as short as it prints it: the number without the words around it, a name and not its sentence. Leave a field out when the paper does not state it for this record.

A record is what the schema table's description counts as one row, with the values the paper itself measured or computed. Leave out a value the paper quotes from other work, a value it only names as a goal or a limit, and a value stated for a range of things and not for one. When the abstract, the results and the conclusion state the same record, give it once, from the passage that states the most of it.
Every number of a record has to be printed in the passage you name. A name or a condition may be printed elsewhere in the paper (the methods often give it): look for it before leaving it out, and copy it as printed there. A value that the paper does not print in those words is refused.
Decide each field by its description in the schema, not by its name. A required field is one every record should have: look hardest for those. Do not fill a field in from what is usual elsewhere.

When the text states no record of the schema, call none with a line on what the paper is.
