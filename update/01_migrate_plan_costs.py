"""Migrate the removed product.cost.plan.cost model and drop its table.

Run once, after updating product_cost_plan and its active extensions::

    trytond-console -c <config> -d <database> \
        --file update/migrate_plan_costs.py

If a source table or required field no longer exists, the script exits
without changes. The active extensions must no longer register
product.cost.plan.cost (including product_cost_plan_margin).

Manual costs retain their type and internal_cost, without applying a margin.
The legacy table is dropped only after migrating all records successfully.
All changes are committed together at the end. Subsequent runs skip migration
because the source table no longer exists. If an earlier version already
migrated the data while preserving the source table, review the migrated data
before running this script again.
"""

import sys
from decimal import Decimal

from sql import Table

from trytond import backend
from trytond.pool import Pool
from trytond.transaction import Transaction


def print_progress(label, done, total):
    percent = 100 * done // total if total else 100
    if done and percent == 100 * (done - 1) // total:
        return
    filled = percent // 5
    bar = '#' * filled + '-' * (20 - filled)
    terminal = sys.stdout.isatty()
    print(('\r' if terminal else '')
        + f'{label} [{bar}] {percent:3}%  {done}/{total}',
        end='' if terminal and done < total else '\n', flush=True)


def migrate_costs():
    print('Checking active extensions and database schema...', flush=True)
    pool = Pool()
    if any(name == 'product.cost.plan.cost'
            for name, _ in pool.iterobject()):
        raise RuntimeError(
            'Update active extensions before removing product.cost.plan.cost.')
    Plan = pool.get('product.cost.plan')
    CostType = pool.get('product.cost.plan.cost.type')
    AdditionalCost = pool.get('product.cost.plan.additional_cost')

    transaction = Transaction()
    cursor = transaction.connection.cursor()
    legacy_cost = Table('product_cost_plan_cost')
    cost_type = CostType.__table__()
    plan = Plan.__table__()

    for table, columns in (
            (legacy_cost, ('id', 'plan', 'type', 'system', 'margin_percent',
                    'internal_cost')),
            (cost_type, ('id', 'plan_field_name')),
            (plan, ('id',))):
        if not backend.TableHandler.table_exist(table._name):
            print('Skipping migration: table %s is missing.' % table._name)
            return
        # Inspect columns without creating or altering the legacy tables.
        cursor.execute(*table.select(limit=0))
        existing_columns = {column[0] for column in cursor.description}
        for column in columns:
            if column not in existing_columns:
                print('Skipping migration: column %s.%s is missing.'
                    % (table._name, column))
                return

    print('Loading legacy plan costs...', flush=True)
    cursor.execute(*legacy_cost.join(
            cost_type, type_='LEFT',
            condition=legacy_cost.type == cost_type.id).join(
            plan, type_='LEFT',
            condition=legacy_cost.plan == plan.id).select(
                legacy_cost.id,
                legacy_cost.plan,
                cost_type.id,
                legacy_cost.system,
                cost_type.plan_field_name,
                legacy_cost.margin_percent,
                legacy_cost.internal_cost,
                plan.id,
                order_by=[legacy_cost.plan, legacy_cost.id]))
    rows = cursor.fetchall()

    margin_fields = {
        'products_cost': 'products_cost_margin',
        'operations_cost': 'operations_cost_margin',
        }
    margins = {}
    additional_costs = []
    # Validate every source line before writing anything.
    print_progress('Legacy costs validated', 0, len(rows))
    for done, (cost_id, plan_id, type_id, system, field_name, margin, cost,
            existing_plan_id) in enumerate(rows, 1):
        if existing_plan_id is None or type_id is None:
            raise RuntimeError(
                'Legacy cost %s has a missing plan or cost type.' % cost_id)
        if system:
            if field_name not in margin_fields:
                raise RuntimeError(
                    'Unsupported system cost %s: %s.' % (cost_id, field_name))
            target_field = margin_fields[field_name]
            if target_field not in Plan._fields:
                print('Skipping migration: plan field %s is missing.'
                    % target_field)
                return
            values = margins.setdefault(plan_id, {})
            margin = float(margin or 0)
            if target_field in values and values[target_field] != margin:
                raise RuntimeError(
                    'Conflicting %s values on plan %s.'
                    % (target_field, plan_id))
            # Tryton stores percentages as fractions in both models.
            values[target_field] = margin
        else:
            additional_costs.append({
                    'plan': plan_id,
                    'type': type_id,
                    'calculation': 'fixed',
                    'cost': cost if cost is not None else Decimal(0),
                    })
        print_progress('Legacy costs validated', done, len(rows))

    print_progress('Plan margins updated', 0, len(margins))
    for done, (plan_id, values) in enumerate(margins.items(), 1):
        Plan.write([Plan(plan_id)], values)
        print_progress('Plan margins updated', done, len(margins))
    if additional_costs:
        print(f'Creating {len(additional_costs)} fixed additional costs...',
            flush=True)
        AdditionalCost.create(additional_costs)

    print('Dropping product_cost_plan_cost...', flush=True)
    backend.TableHandler.drop_table(
        'product.cost.plan.cost', legacy_cost._name)
    print('Committing transaction...', flush=True)
    transaction.commit()
    print('Migrated margins on %s plans; created %s fixed additional costs; '
        'dropped product_cost_plan_cost.'
        % (len(margins), len(additional_costs)))


migrate_costs()
