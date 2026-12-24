"""Remove obsolete cost types and columns if they exist.

Run after updating product_cost_plan and its active extensions::

    trytond-console -c <config> -d <database> \
        --file update/migrate_plan_cost_types.py

Run migrate_plan_costs.py first if the legacy cost table exists: it still
reads plan_field_name and drops the table after migrating its records.
This cleanup refuses to run while that table exists or obsolete types are
used by additional costs. This cleanup can be run more than once.
"""

import sys

from trytond import backend
from trytond.pool import Pool
from trytond.transaction import Transaction


columns = ('system', 'plan_field_name', 'minimum_percent')
total = len(columns) + 3  # Legacy table, cost types, columns and commit.


def print_progress(done, label):
    percent = 100 * done // total
    filled = percent // 5
    bar = '#' * filled + '-' * (20 - filled)
    terminal = sys.stdout.isatty()
    print(('\r' if terminal else '')
        + f'{label:<40} [{bar}] {percent:3}%  {done}/{total}',
        end='' if terminal and done < total else '\n', flush=True)


pool = Pool()
CostType = pool.get('product.cost.plan.cost.type')
AdditionalCost = pool.get('product.cost.plan.additional_cost')

print_progress(0, 'Checking the legacy cost table...')
if backend.TableHandler.table_exist('product_cost_plan_cost'):
    raise RuntimeError(
        'Run migrate_plan_costs.py before removing obsolete cost types: '
        'product_cost_plan_cost still exists.')

print_progress(1, 'Checking obsolete cost types...')
with Transaction().set_context(language='en'):
    cost_types = CostType.search([
            ('name', 'in', ['Raw materials', 'Operations']),
            ])
    if cost_types:
        if AdditionalCost.search([
                    ('type', 'in', [cost_type.id for cost_type in cost_types]),
                    ], limit=1):
            raise RuntimeError(
                'Cannot remove obsolete cost types: '
                'they are still used by additional costs.')
        print_progress(1, 'Deleting obsolete cost types...')
        CostType.delete(cost_types)

table = CostType.__table_handler__()

for done, column in enumerate(columns, start=2):
    print_progress(done, f'Checking column {column}...')
    if table.column_exist(column):
        print_progress(done, f'Dropping column {column}...')
        table.drop_column(column)

print_progress(total - 1, 'Committing the transaction...')
Transaction().commit()
print_progress(total, 'Cost type cleanup complete.')
