"""Regression for pre-run validation of conditions with dynamic operands."""
import copy
from app.contracts import WorkflowDefinition
from app.errors import AppError
from app.runner.graph import validate_graph


def validate(conditions):
    flow=WorkflowDefinition.model_validate({
        'schemaVersion':'2.0', 'name':'条件组校验',
        'input_schema':{'type':'object','properties':{'fee':{'type':'integer'}}},
        'nodes':[{'id':'start','type':'start'},
                 {'id':'gate','type':'if_else','inputs':{'conditions':conditions},
                  'config':{'logical_operator':'and'}},
                 {'id':'yes','type':'output','inputs':{'text':'可受理'}},
                 {'id':'no','type':'output','inputs':{'text':'退回'}}],
        'edges':[{'source':'start','target':'gate'},
                 {'source':'gate','source_port':'true','target':'yes'},
                 {'source':'gate','source_port':'false','target':'no'}]})
    validate_graph(flow)


if __name__=='__main__':
    item={'left':{'$ref':'inputs.fee'},'operator':'gt','right':0}
    def group(items):return {'logical_operator':'or','conditions':copy.deepcopy(items)}
    validate([item]*16)
    validate([group([item]*15),group([item]*15)])
    for invalid in [[item]*17,[group([item]*17)],[group([item]*16),group([item]*15)],
                    [group([group([group([group([item])])])])]]:
        try:validate(invalid)
        except AppError as error:
            assert error.code=='INVALID_WORKFLOW'
            assert error.details['errors'][0]['rule']=='condition_group'
            assert error.details['errors'][0]['node_id']=='gate'
        else:raise AssertionError('oversized group admitted')
    print('DYNAMIC_CONDITION_LIMITS_OK')
