# The COPYRIGHT file at the top level of this repository contains the full
# copyright notices and license terms.
from decimal import Decimal

from trytond.exceptions import UserError
from trytond.i18n import gettext
from trytond.model import ModelSQL, ModelView, fields
from trytond.modules.product import price_digits, round_price
from trytond.pool import Pool, PoolMeta
from trytond.pyson import Bool, Equal, Eval, If

_ZERO = Decimal(0)


class PlanOperationLine(ModelSQL, ModelView):
    'Product Cost Plan Operation Line'
    __name__ = 'product.cost.plan.step_line'

    plan = fields.Many2One('product.cost.plan', 'Plan', required=True,
        ondelete='CASCADE')
    name = fields.Char('Name')
    operation = fields.Many2One('production.routing.operation', 'Operation',
        domain=[
            If(Bool(Eval('work_center_category')),
                ('work_center_category', '=', Eval('work_center_category')),
                ()),
            ],
        depends=['work_center_category'])
    work_center_category = fields.Many2One('production.work.center.category',
        'Work Center Category', states={
            'readonly': Bool(Eval('operation')) | Bool(Eval('work_center')),
            }, depends=['operation', 'work_center'])
    work_center = fields.Many2One('production.work.center', 'Work Center',
        domain=[
            If(Bool(Eval('work_center_category')),
                ('category', '=', Eval('work_center_category')),
                ()),
            ],
        depends=['work_center_category'])
    cost_price = fields.Numeric('Cost Price', digits=price_digits, states={
            'required': Equal(Eval('cost_employeee', None), None),
            })
    cost_employeee = fields.Numeric('Cost Price (Employee)',
        digits=price_digits, states={
            'required': Equal(Eval('cost_price', None), None),
            })
    calculation = fields.Selection([
            ('standard', 'Standard'),
            ('fixed', 'Fixed'),
            ], 'Calculation', required=True,
        help='Use Standard to multiply the amount of time by the number of '
        'units produced. Use Fixed to use the indicated time once for the '
        'full plan quantity.')
    cost_method = fields.Selection([
            ('hour', 'Per Hour'),
            ('cycle', 'Per Cycle'),
            ], 'Cost Method', required=True, states={
            'invisible': Eval('calculation') == 'fixed',
            }, depends=['calculation'])
    time = fields.TimeDelta('Time', states={
            'required': ~Equal(Eval('cost_price', None), None),
            })
    time_employee = fields.TimeDelta('Time (Employee)', states={
            'required': ~Equal(Eval('cost_employeee', None), None),
            })
    # TODO: What do we do with this field?
    quantity_digits = fields.Function(fields.Integer('Quantity Digits'),
        'on_change_with_quantity_digits')
    quantity = fields.Float('Quantity',
        digits=(16, Eval('quantity_digits', 2)),
        states={
            'required': Eval('calculation') == 'standard',
            'invisible': Eval('calculation') != 'standard',
            },
        depends=['calculation', 'quantity_digits'],
        help='Quantity of the plan product processed by the specified time.')
    unit_cost = fields.Function(fields.Numeric('Unit Cost',
            digits=price_digits,
            help="The cost of this operation for each unit of plan's "
            "product."),
        'get_unit_cost')

    @staticmethod
    def default_calculation():
        return 'standard'

    @staticmethod
    def default_cost_method():
        return 'hour'

    @fields.depends('plan', '_parent_plan.uom')
    def on_change_with_quantity_digits(self, name=None):
        if self.plan and self.plan.uom:
            return self.plan.uom.digits
        return 2

    @fields.depends('operation', 'work_center_category', 'work_center')
    def on_change_work_center_category(self):
        if (self.operation and self.operation.work_center_category
                != self.work_center_category):
            self.operation = None
        if (self.work_center and self.work_center.category
                != self.work_center_category):
            self.work_center = None

    @fields.depends('operation', 'work_center', 'work_center_category')
    def on_change_operation(self):
        if self.operation:
            self.work_center_category = self.operation.work_center_category
            if (self.work_center and self.work_center.category
                    != self.work_center_category):
                self.work_center = None

    @fields.depends('cost_method', 'cost_price', 'operation', 'work_center',
        'work_center_category')
    def on_change_work_center(self):
        if (not self.operation and self.work_center
                and self.work_center.category):
            self.work_center_category = self.work_center.category
        if self.work_center and self.work_center.cost_method:
            self.cost_method = self.work_center.cost_method
        if self.work_center and not self.cost_price:
            if getattr(self.work_center, 'cost_price', None):
                self.cost_price = self.work_center.cost_price

    def get_unit_cost(self, name=None):
        unit_cost = self.get_total_cost(1, round=False)
        unit_cost += self.get_operator_total_cost(1, round=False)
        return round_price(unit_cost)

    def get_total_cost(self, expected_quantity, round=True):
        return self._get_total_cost(
            expected_quantity, self.cost_price, self.time, round)

    def get_operator_total_cost(self, expected_quantity, round=True):
        return self._get_total_cost(
            expected_quantity, self.cost_employeee, self.time_employee, round)

    def _get_total_cost(self, expected_quantity, price, time, round):
        if not price or not self.plan or not expected_quantity:
            return _ZERO
        if self.calculation == 'standard':
            if not self.quantity:
                return _ZERO
            factor = Decimal(str(expected_quantity / self.quantity))
        else:
            factor = Decimal(1)

        if self.cost_method == 'cycle':
            total_cost = price * factor
        else:
            if not time:
                return _ZERO
            hours = Decimal(str(time.total_seconds())) / Decimal('3600')
            total_cost = hours * price * factor

        if not round:
            return total_cost
        return round_price(total_cost or _ZERO)

    @classmethod
    def validate(cls, lines):
        super().validate(lines)


class Plan(metaclass=PoolMeta):
    __name__ = 'product.cost.plan'

    operations = fields.One2Many('product.cost.plan.step_line', 'plan',
        'Operations')
    operations_cost_margin = fields.Float('Operations Cost Margin %',
        digits=price_digits, required=True)

    @staticmethod
    def default_operations_cost_margin():
        return 0.0

    def _get_product_bom(self, bom):
        product_bom = super()._get_product_bom(bom)
        if self.operations:
            self._check_routing_step_lines()
            product_bom.routing = self._create_routing(
                bom.name, bom, self._get_current_routing())
        return product_bom

    def _get_current_routing(self):
        if self.product and self.bom:
            routings = {line.routing for line in self.product.boms
                if line.bom == self.bom and line.routing}
            if len(routings) == 1:
                return routings.pop()

    def _check_routing_step_lines(self):
        for step_line in self.operations:
            if not (step_line.operation and step_line.calculation
                    and step_line.time
                    and (step_line.calculation == 'fixed'
                        or (step_line.quantity and step_line.quantity > 0))):
                raise UserError(gettext(
                        'product_cost_plan.'
                        'msg_step_lines_missing_routing_information',
                        plan=self.rec_name))

    def _create_routing(self, name, bom, routing=None):
        pool = Pool()
        Routing = pool.get('production.routing')
        RoutingBOM = pool.get('production.routing-production.bom')
        Uom = pool.get('product.uom')

        quantity = sum(Uom.compute_qty(
                output.unit, output.quantity, self.uom, round=False)
            for output in bom.outputs if output.product == self.product)
        steps = [self._get_routing_step(line, quantity)
            for line in self.operations]
        if (not routing or len(routing.steps) != len(steps)
                or not all(self._routing_step_matches(step, values)
                    for step, values in zip(routing.steps, steps))):
            routing, = Routing.create([{
                        'name': name,
                        'steps': [('create', steps)],
                        }])
        RoutingBOM.create([{
                    'routing': routing.id,
                    'bom': bom.id,
                    }])
        return routing

    def _routing_step_matches(self, step, values):
        return (step.operation.id == values['operation']
            and step.calculation == values['calculation']
            and step.time == values['time'])

    def _get_routing_step(self, step_line, quantity):
        time = step_line.time
        if step_line.calculation == 'standard':
            time *= quantity / step_line.quantity
        return {
            'operation': step_line.operation.id,
            'calculation': step_line.calculation,
            'time': time,
            }


class PlanScale(metaclass=PoolMeta):
    __name__ = 'product.cost.plan.scale'

    operations_cost = fields.Function(fields.Numeric('Operations Cost',
            digits=price_digits),
        'get_operations_cost')

    operator_cost = fields.Function(fields.Numeric('Employee Cost',
            digits=price_digits),
        'get_operator_cost')

    def get_cost_price(self, name=None):
        cost = super().get_cost_price(name)
        return cost + self.operations_cost + self.operator_cost

    def get_list_price(self, name=None):
        list_price = super().get_list_price(name)
        list_price += self.get_operations_cost_margin()
        return list_price

    def get_operations_cost_margin(self):
        if not self.plan:
            return Decimal(0)
        margin = Decimal(str(self.plan.operations_cost_margin or 0))
        return round_price(self.operations_cost * margin)

    def get_operations_cost(self, name=None):
        quantity = self._get_plan_quantity()
        if not quantity:
            return _ZERO
        cost = sum((line.get_total_cost(quantity, round=False)
                for line in self.plan.operations), _ZERO)
        return round_price(cost / Decimal(str(self.quantity)))

    def get_operator_cost(self, name=None):
        quantity = self._get_plan_quantity()
        if not quantity:
            return _ZERO
        cost = sum((line.get_operator_total_cost(quantity, round=False)
                for line in self.plan.operations), _ZERO)
        return round_price(cost / Decimal(str(self.quantity)))


class ProductBom(metaclass=PoolMeta):
    __name__ = 'product.product-production.bom'

    @classmethod
    def write(cls, *args):
        actions = iter(args)
        new_args = []
        for product_boms, values in zip(actions, actions):
            values = values.copy()
            if 'bom' in values and 'routing' not in values:
                # Reset stale routing when the BOM is replaced so the
                # production_routing domain remains valid during the write.
                values['routing'] = None
            new_args.extend((product_boms, values))
        super().write(*new_args)
