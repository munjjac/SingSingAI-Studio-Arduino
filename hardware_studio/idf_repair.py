"""Bounded structural recovery for local-agent hardware initialization."""
import re
from tree_sitter import Language, Parser
import tree_sitter_c
from .idf_codegen import inspect_repeated_allocations, source_without_comments


def initialization_moves(files, selected):
    """Move unconditional, no-argument allocating helpers before their loop.

    Only already-selected existing functions qualify. Helpers must be defined
    locally and proven to allocate a known hardware handle. Conditional calls,
    arguments, finite loops, cleanup loops and newly invented functions are not
    guessed. The caller reapplies each replacement through its original AST
    scope/hash transaction before compilation and saving.
    """
    combined='\n'.join(v for p,v in files.items() if p.endswith(('.c','.h')))
    names={item['function'] for item in inspect_repeated_allocations(combined)}
    if not names:return []
    parser=Parser(Language(tree_sitter_c.language())); repairs=[]
    for path,allowed_names in selected.items():
        data=files[path].encode(); root=parser.parse(data).root_node
        def text(node):return data[node.start_byte:node.end_byte].decode() if node else ''
        for fn in root.named_children:
            if fn.type!='function_definition':continue
            declaration=fn.child_by_field_name('declarator');name=text(declaration.child_by_field_name('declarator')) if declaration else ''
            if name not in allowed_names:continue
            edits=[]; moved=[]; body=fn.child_by_field_name('body')
            # Only a top-level infinite polling loop is recovered automatically.
            for loop in body.named_children if body else []:
                if loop.type not in ('while_statement','for_statement'):continue
                condition=loop.child_by_field_name('condition')
                if condition is not None and re.sub(r'[\s()]','',text(condition)) not in ('1','true'):continue
                loop_body=loop.child_by_field_name('body')
                if loop_body is None:continue
                if re.search(r'\b(?:adc_oneshot_del_unit|led_strip_del|rmt_del_channel)\s*\(', source_without_comments(text(loop_body))):continue
                statements=[]
                for statement in loop_body.named_children:
                    if statement.type!='expression_statement' or len(statement.named_children)!=1:continue
                    call=statement.named_children[0]
                    if call.type!='call_expression':continue
                    callee=text(call.child_by_field_name('function'))
                    args=call.child_by_field_name('arguments')
                    if callee in names and args and not [a for a in args.named_children if a.type!='comment']:
                        statements.append(statement);moved.append(callee)
                if not statements:continue
                indent=data[data.rfind(b'\n',fn.start_byte,loop.start_byte)+1:loop.start_byte]
                if indent.strip():continue
                prefix=b''.join(data[s.start_byte:s.end_byte]+b'\n'+indent for s in statements)
                edits.append((loop.start_byte,loop.start_byte,prefix))
                edits.extend((s.start_byte,s.end_byte,b'') for s in statements)
            if edits:
                value=data[fn.start_byte:fn.end_byte]
                for start,end,new in sorted(edits,reverse=True):
                    value=value[:start-fn.start_byte]+new+value[end-fn.start_byte:]
                repairs.append({'path':path,'name':name,'replacement':value.decode(),'moved':moved})
    return repairs
