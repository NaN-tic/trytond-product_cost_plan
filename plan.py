# The COPYRIGHT file at the top level of this repository contains the full
# copyright notices and license terms.
from decimal import Decimal
# from sql import Null
from trytond.model import (
    ModelSQL, ModelView, DeactivableMixin, Unique, fields, tree)
from trytond.pool import Pool
from trytond.pyson import Eval, Bool, If
from trytond.transaction import Transaction
from trytond.wizard import Wizard, StateView, StateAction, Button
from trytond.i18n import gettext
from trytond.exceptions import UserWarning
from trytond.modules.product import price_digits, round_price
from trytond.model.exceptions import ValidationError

__all__ = ['PlanAdditionalCostType', 'PlanAdditionalCost', 'Plan', 'PlanScale',
    'PlanBOM', 'PlanProductLine', 'CreateBomStart', 'CreateBom']

UOM_DIGITS = (16, Eval('uom_digits', 2))


class Plan(DeactivableMixin, ModelSQL, ModelView):
    'Product Cost Plan'
    __name__ = 'product.cost.plan'

    number = fields.Char('Number', readonly=True)
    name = fields.Char('Name', required=True)
    product = fields.Many2One('product.product', 'Product')
    product_uom_category = fields.Function(
        fields.Many2One('product.uom.category', 'Product UoM Category'),
        'on_change_with_product_uom_category')
    # Quantity and UoM produced from the quantities listed in products
    # (e.g. 1 metal bar in products yields 4 units here).
    # WARNING: When using scales, a scale quantity that is not a multiple of
    # the plan quantity (in the same UoM) may cause calculation errors.
    quantity = fields.Float('Quantity', digits=UOM_DIGITS,
        required=True, domain=[
            ('quantity', '>', 0),
            ])
    uom = fields.Many2One('product.uom', 'UoM', required=True, domain=[
            If(Bool(Eval('product')),
                ('category', '=', Eval('product_uom_category')),
                ('id', '!=', -1)),
            ],
        states={
            'editable': ~Bool(Eval('product')),
            })
    uom_digits = fields.Function(fields.Integer('UoM Digits'),
        'on_change_with_uom_digits')
    bom = fields.Many2One('production.bom', 'BOM', domain=[
        ('output_products', '=', Eval('product', 0)),
        ])
    boms = fields.One2Many('product.cost.plan.bom_line', 'plan', 'BOMs')
    products = fields.One2Many('product.cost.plan.product_line', 'plan',
        'Products')
    all_products = fields.Function(fields.Many2Many(
            'product.cost.plan.product_line', None, None, 'All Products'),
        'get_all_products')
    products_cost = fields.Function(fields.Numeric('Products Cost',
            digits=price_digits),
        'get_products_cost')
    additional_costs = fields.One2Many('product.cost.plan.additional_cost',
        'plan', 'Additional Costs')
    products_cost_margin = fields.Float('Products Cost Margin %',
        digits=price_digits, required=True)
    additional_costs_margin = fields.Float('Additional Costs Margin %',
        digits=price_digits, required=True)
    scales = fields.One2Many('product.cost.plan.scale', 'plan', 'Scaling')
    product_cost_price = fields.Function(fields.Numeric('Product Cost Price',
            digits=price_digits),
        'on_change_with_product_cost_price')
    product_list_price = fields.Function(fields.Numeric('Product List Price',
            digits=price_digits),
        'on_change_with_product_list_price')
    notes = fields.Text('Notes')

    @classmethod
    def __setup__(cls):
        super(Plan, cls).__setup__()
        cls._buttons.update({
                'compute': {
                    'icon': 'tryton-spreadsheet',
                    },
                })

    @staticmethod
    def default_products_cost_margin():
        return 0.0

    @staticmethod
    def default_additional_costs_margin():
        return 0.0

    @staticmethod
    def default_scales():
        if Transaction().user == 0:
            return []
        return [{}]

    def get_rec_name(self, name):
        res = '[%s]' % self.number
        if self.name:
            res += ' ' + self.name
        elif self.product:
            res += ' ' + self.product.rec_name
        return res

    @classmethod
    def search_rec_name(cls, name, clause):
        return ['OR',
            ('number',) + tuple(clause[1:]),
            ('name',) + tuple(clause[1:]),
            ('product',) + tuple(clause[1:]),
            ]

    @fields.depends('product', 'bom', 'boms', 'uom',
        methods=['on_change_with_bom', 'find_boms'])
    def on_change_product(self):
        self.bom = None
        if self.product:
            self.name = self.product.rec_name
        bom = self.on_change_with_bom()
        self.bom = bom
        self.boms = [x[1] for x in self.find_boms()]
        if self.product:
            self.uom = self.product.default_uom

    @fields.depends('uom')
    def on_change_with_uom_digits(self, name=None):
        return self.uom.digits if self.uom else 2

    @fields.depends('product', 'uom')
    def on_change_with_product_uom_category(self, name=None):
        if self.product:
            return self.product.default_uom_category.id
        if self.uom:
            return self.uom.category.id

    @fields.depends('product')
    def on_change_with_bom(self):
        BOM = Pool().get('production.bom')
        if not self.product:
            return
        boms = BOM.search([('output_products', '=', self.product.id)])
        if boms:
            return boms[0].id

    @fields.depends('bom')
    def find_boms(self, inputs=None):
        res = []
        if not self.bom:
            return res
        if not inputs:
            inputs = self.bom.inputs
        for input_ in inputs:
            if input_.product.boms:
                product_bom = input_.product.boms[0].bom
                res.append((input_.product.id, product_bom.id))
                if product_bom.id not in (x[1] for x in res):
                    res += self.find_boms(product_bom.inputs)
        return res

    @fields.depends('bom', 'boms', 'product')
    def on_change_with_boms(self):
        BomLine = Pool().get('product.cost.plan.bom_line')

        if not self.bom:
            return []

        res = []
        products = set(self.find_boms())
        for product_id, _ in products:
            res.append(BomLine(
                    product=product_id,
                    bom=None,
                    ))
        return res

    def get_all_products(self, name):
        # return all lines in product cost plan (parent and children)
        product_lines = []

        def _get_children(line):
            product_lines.append(line)
            for child in line.children:
                _get_children(child)

        for line in self.products:
            _get_children(line)

        return [x.id for x in product_lines]

    def get_products_cost(self, name):
        if not self.quantity:
            return Decimal(0)
        lines = Plan.get_all_inputs(self.products)
        cost = sum(p.get_total_cost(None, round=False) for p in lines)
        cost /= Decimal(str(self.quantity))
        return round_price(cost)

    @fields.depends('product')
    def on_change_with_product_cost_price(self, name=None):
        return self.product.cost_price if self.product else None

    @fields.depends('product')
    def on_change_with_product_list_price(self, name=None):
        return self.product.list_price_used if self.product else None

    @classmethod
    def clean(cls, plans):
        pool = Pool()
        ProductLine = pool.get('product.cost.plan.product_line')
        Warning = Pool().get('res.user.warning')

        product_lines = ProductLine.search([
                ('plan', 'in', [p.id for p in plans]),
                ])
        if product_lines:
            key = 'task_product_lines_will_be_removed.%d' % product_lines[0].id
            if Warning.check(key):
                raise UserWarning(key,
                    gettext('product_cost_plan.product_lines_will_be_removed'))
            ProductLine.delete(product_lines)

    @classmethod
    @ModelView.button
    def compute(cls, plans):
        pool = Pool()
        ProductLine = pool.get('product.cost.plan.product_line')

        cls.clean(plans)

        to_create = []
        for plan in plans:
            if plan.product and plan.bom:
                to_create.extend(plan.explode_bom(plan.product, plan.bom,
                        plan.quantity, plan.uom))
        if to_create:
            ProductLine.create(to_create)

    def explode_bom(self, product, bom, quantity, uom):
        "Returns products for the especified products"
        pool = Pool()
        Input = pool.get('production.bom.input')
        res = []

        plan_boms = {}
        for plan_bom in self.boms:
            if plan_bom.bom:
                plan_boms[plan_bom.product.id] = plan_bom.bom

        factor = bom.compute_factor(product, quantity, uom)

        for input_ in bom.inputs:
            product = input_.product
            if product.id in plan_boms:
                quantity = Input.compute_quantity(input_, factor)
                res.extend(self.explode_bom(product, plan_boms[product.id],
                        quantity, input_.unit))
            else:
                line = self.get_product_line(input_, factor)
                if line:
                    line['plan'] = self.id
                    res.append(line)
        return res

    def get_product_line(self, input_, factor):
        """
        Returns a dict with values of the new line to create
        params:
            *input_*: Production.bom.input record for the product
            *factor*: The factor to calculate the quantity
        """
        pool = Pool()
        UoM = pool.get('product.uom')
        Input = pool.get('production.bom.input')

        quantity = Input.compute_quantity(input_, factor)
        party_stock = getattr(input_, 'party_stock', False)
        product_cost_price = Decimal(0)
        cost_price = Decimal(0)
        cost_factor = Decimal(
            UoM.compute_qty(input_.product.default_uom, 1, input_.unit))
        if cost_factor != Decimal(0):
            product_cost_price = Decimal(
                (input_.product.cost_price or Decimal(0)) / cost_factor)
            if not party_stock:
                cost_price = product_cost_price

        return {
            'name': input_.product.rec_name,
            'product': input_.product.id,
            'quantity': quantity,
            'uom': input_.unit.id,
            'party_stock': getattr(input_, 'party_stock', False),
            'product_cost_price': round_price(product_cost_price),
            'cost_price': round_price(cost_price),
            }

    def create_bom(self, name, scale):
        pool = Pool()
        BOM = pool.get('production.bom')
        Warning = pool.get('res.user.warning')
        key = 'not_product_%s' % self.id,
        if not self.product and Warning.check(key):
            raise UserWarning(key,
                gettext('product_cost_plan.lacks_the_product',
                    cost_plan=self.rec_name))
        key = 'bom_already_exists%s' % self.id
        if self.bom and Warning.check(key):
            raise UserWarning(key,
                gettext('product_cost_plan.bom_already_exists',
                    cost_plan=self.rec_name))

        bom = BOM()
        bom.name = name
        factor = scale._get_plan_quantity() / self.quantity
        bom.inputs = self._get_bom_inputs(factor)
        bom.outputs = self._get_bom_outputs(scale)
        bom.save()
        product_bom = self._get_product_bom(bom)
        product_bom.save()
        self.bom = bom
        self.save()
        return bom

    def _get_product_bom(self, bom):
        pool = Pool()
        ProductBOM = pool.get('product.product-production.bom')
        return ProductBOM(product=self.product, bom=bom)

    def _get_bom_outputs(self, scale):
        pool = Pool()
        BOMOutput = pool.get('production.bom.output')
        outputs = []
        if self.product:
            output = BOMOutput()
            output.product = self.product
            output.unit = scale.uom
            output.quantity = scale.quantity
            outputs.append(output)
        return outputs

    @classmethod
    def get_all_inputs(cls, lines):
        lines = [x for x in lines]
        for line in lines:
            if not line.children:
                continue
            lines += cls.get_all_inputs(line.children)
        return list(set(lines))

    def _get_bom_inputs(self, factor):
        pool = Pool()
        Uom = pool.get('product.uom')
        Plan = pool.get('product.cost.plan')

        inputs = {}
        lines = Plan.get_all_inputs(self.products)
        for line in lines:
            if not line.product:
                continue
            input_ = self._get_input_line(line)
            if input_.product.id not in inputs:
                inputs[input_.product.id] = input_
                continue
            existing = inputs[input_.product.id]
            existing.quantity += Uom.compute_qty(input_.unit, input_.quantity,
                existing.unit, round=False)
        for input_ in inputs.values():
            input_.quantity = input_.compute_quantity(factor)
        return list(inputs.values())

    def _get_input_line(self, line):
        'Return the BOM Input line for a product line'
        pool = Pool()
        BOMInput = pool.get('production.bom.input')
        input_ = BOMInput()
        input_.product = line.product
        input_.unit = line.uom
        input_.quantity = line.quantity
        if hasattr(BOMInput, 'party_stock'):
            input_.party_stock = line.party_stock
        parent_line = line.parent
        while parent_line:
            input_.quantity *= parent_line.quantity
            parent_line = parent_line.parent
        return input_

    @classmethod
    def preprocess_values(cls, mode, values):
        values = super().preprocess_values(mode, values)
        if mode != 'create':
            return values

        Config = Pool().get('production.configuration')
        config = Config(1)
        values['number'] = config.product_cost_plan_sequence.get()
        return values

    @classmethod
    def copy(cls, plans, default=None):
        if default is None:
            default = {}
        else:
            default = default.copy()
        default.setdefault('number', None)
        default.setdefault('bom', None)

        return super().copy(plans, default=default)

    @classmethod
    def delete(cls, plans):
        pool = Pool()
        Line = pool.get('product.cost.plan.product_line')

        to_delete = []
        for plan in plans:
            to_delete += [line for line in plan.all_products
                if line.plan is None]
        Line.delete(to_delete)

        super(Plan, cls).delete(plans)


class PlanScale(ModelSQL, ModelView):
    'Product Cost Plan Scale'
    __name__ = 'product.cost.plan.scale'

    plan = fields.Many2One('product.cost.plan', 'Plan', required=True,
        ondelete='CASCADE')
    quantity = fields.Float('Quantity', digits=UOM_DIGITS,
        required=True, domain=[
            ('quantity', '>', 0),
            ])
    uom = fields.Many2One('product.uom', 'UoM', required=True, domain=[
            If(Bool(Eval('_parent_plan', {}).get('product_uom_category')),
                ('category', '=',
                    Eval('_parent_plan', {}).get('product_uom_category')),
                ('category', '!=', -1)),
            ])
    products_cost = fields.Function(fields.Numeric('Products Cost',
            digits=price_digits), 'get_products_cost')
    additional_cost = fields.Function(fields.Numeric('Additional Cost',
            digits=price_digits), 'get_additional_cost')
    cost_price = fields.Function(fields.Numeric('Unit Cost Price',
            digits=price_digits), 'get_cost_price')
    list_price = fields.Function(fields.Numeric('Unit List Price',
            digits=price_digits), 'get_list_price')
    #
    uom_digits = fields.Function(fields.Integer('UoM Digits'),
        'on_change_with_uom_digits')

    @classmethod
    def __setup__(cls):
        super(PlanScale, cls).__setup__()
        cls._buttons.update({
                'update_product_cost_price': {
                    'icon': 'tryton-refresh',
                    },
                'update_product_list_price': {
                    'icon': 'tryton-refresh',
                    },
                })

    @fields.depends('uom')
    def on_change_with_uom_digits(self, name=None):
        return self.uom.digits if self.uom else 2

    def get_rec_name(self, name):
        pool = Pool()
        Lang = pool.get('ir.lang')
        quantity = Lang.get().format_number_symbol(
            self.quantity, self.uom, digits=self.uom.digits)
        return f"{quantity} @ {self.plan.name}"

    def _get_plan_quantity(self):
        pool = Pool()
        Uom = pool.get('product.uom')
        if not (self.quantity and self.plan and self.uom and self.plan.uom):
            return 0
        return Uom.compute_qty(
            self.uom, self.quantity, self.plan.uom, round=False)

    def get_products_cost(self, name=None):
        pool = Pool()
        Uom = pool.get('product.uom')

        if (self.plan and self.plan.products_cost
                and self.plan.uom and self.uom):
            return round_price(Uom.compute_price(self.plan.uom,
                    self.plan.products_cost, self.uom))
        return Decimal(0)

    def get_cost_price(self, name=None):
        return self.products_cost + self.additional_cost

    def get_list_price(self, name=None):
        list_price = self.get_cost_price()
        list_price += self.get_products_cost_margin()
        list_price += self.get_additional_cost_margin()
        return list_price

    def get_products_cost_margin(self):
        if not self.plan:
            return Decimal(0)
        margin = Decimal(str(self.plan.products_cost_margin or 0))
        return round_price(self.products_cost * margin)

    def get_additional_cost_margin(self):
        if not self.plan:
            return Decimal(0)
        margin = Decimal(str(self.plan.additional_costs_margin or 0))
        return round_price(self.additional_cost * margin)

    def get_additional_cost(self, name=None):
        if not self.plan:
            return Decimal(0)

        additional_cost = Decimal(0)
        quantity_scale = Decimal(str(self.quantity or 0))

        for x in self.plan.additional_costs:
            if not x.cost:
                continue
            if x.calculation == 'fixed':
                additional_cost += x.cost
            elif quantity_scale:
                additional_cost += x.cost / quantity_scale

        return additional_cost

    @classmethod
    @ModelView.button
    def update_product_cost_price(cls, scales):
        for scale in scales:
            if not scale.plan or not scale.plan.product:
                continue
            scale._update_product_cost_price()
            scale.plan.product.save()
            scale.plan.product.template.save()

    def _update_product_cost_price(self):
        pool = Pool()
        Uom = pool.get('product.uom')

        product = self.plan.product
        assert product
        cost_price = Uom.compute_price(self.uom, self.cost_price,
            product.default_uom)
        if hasattr(product.__class__, 'cost_price'):
            product.cost_price = round_price(cost_price)
        else:
            product.template.cost_price = round_price(cost_price)

    @classmethod
    @ModelView.button
    def update_product_list_price(cls, scales):
        for scale in scales:
            if not scale.plan or not scale.plan.product:
                continue
            scale._update_product_list_price()
            scale.plan.product.save()
            scale.plan.product.template.save()

    def _update_product_list_price(self):
        pool = Pool()
        Uom = pool.get('product.uom')

        product = self.plan.product
        assert product
        list_price = Uom.compute_price(self.uom, self.list_price,
            product.default_uom)
        if product.list_price is not None:
            product.list_price = round_price(list_price)
        else:
            product.template.list_price = round_price(list_price)


class PlanAdditionalCost(ModelSQL, ModelView):
    'Plan Additional Cost'
    __name__ = 'product.cost.plan.additional_cost'

    plan = fields.Many2One('product.cost.plan', 'Plan', required=True,
        ondelete='CASCADE')
    type = fields.Many2One('product.cost.plan.cost.type', 'Type',
        required=True)
    calculation = fields.Selection([
            ('standard', 'Standard'),
            ('fixed', 'Fixed'),
            ], 'Calculation')
    cost = fields.Numeric('Cost', digits=price_digits, required=True)

    @classmethod
    def __setup__(cls):
        super().__setup__()
        table = cls.__table__()
        cls._sql_constraints += [
            ('plan_type_unique', Unique(table, table.plan, table.type),
                'product_cost_plan.msg_additional_cost_type_unique'),
            ]

    @staticmethod
    def default_calculation():
        return 'standard'

    def get_rec_name(self, name):
        return self.type.rec_name


class PlanAdditionalCostType(ModelSQL, ModelView):
    'Plan Additional Cost Type'
    __name__ = 'product.cost.plan.cost.type'

    name = fields.Char('Name', required=True, translate=True)


class PlanBOM(ModelSQL, ModelView):
    'Product Cost Plan BOM'
    __name__ = 'product.cost.plan.bom_line'

    plan = fields.Many2One('product.cost.plan', 'Plan', required=True,
        ondelete='CASCADE')
    product = fields.Many2One('product.product', 'Product', required=True)
    bom = fields.Many2One('production.bom', 'BOM', domain=[
            ('output_products', '=', Eval('product', 0)),
            ])

    def get_rec_name(self, name):
        parts = []
        if self.product:
            parts.append(self.product.rec_name)
        if self.plan:
            parts.append(self.plan.rec_name)
        return ' — '.join(parts) or super().get_rec_name(name)

    @classmethod
    def search_rec_name(cls, name, clause):
        operator = 'AND' if clause[1].startswith(('!', 'not ')) else 'OR'
        return [operator,
            ('product.rec_name', *clause[1:]),
            ('plan.rec_name', *clause[1:]),
            ]


class PlanProductLine(ModelSQL, ModelView, tree(separator='/')):
    'Product Cost Plan Product Line'
    __name__ = 'product.cost.plan.product_line'

    name = fields.Char('Name')
    sequence = fields.Integer('Sequence')
    parent = fields.Many2One('product.cost.plan.product_line', 'Parent')
    children = fields.One2Many('product.cost.plan.product_line', 'parent',
        'Children')
    plan = fields.Many2One('product.cost.plan', 'Plan', ondelete='CASCADE')
    product = fields.Many2One('product.product', 'Product', domain=[
        ('type', '!=', 'service'),
        ])
    quantity = fields.Float('Quantity', required=True,
        digits=UOM_DIGITS)
    product_uom_category = fields.Function(
        fields.Many2One('product.uom.category', 'Product Uom Category'),
        'on_change_with_product_uom_category')
    uom = fields.Many2One('product.uom', 'UoM', required=True,
        domain=[
            If(Bool(Eval('product_uom_category')),
                ('category', '=', Eval('product_uom_category')),
                ('category', '!=', -1)),
        ])
    uom_digits = fields.Function(fields.Integer('UoM Digits'),
        'on_change_with_uom_digits')
    party_stock = fields.Boolean('Party Stock',
        help='Use stock owned by party instead of company stock.')
    product_cost_price = fields.Numeric('Product Cost Price', digits=price_digits,
        states={
            'editable': False,
        })
    cost_price = fields.Numeric('Cost Price', required=True,
        digits=price_digits)
    unit_cost = fields.Function(fields.Numeric('Unit Cost', digits=price_digits,
        help="The cost of this product for each unit of plan's product."),
        'get_unit_cost')
    total_cost = fields.Function(fields.Numeric('Total Cost', digits=price_digits,
        help="The cost of this product for total plan's quantity."),
        'get_total_cost')

    @classmethod
    def __setup__(cls):
        super(PlanProductLine, cls).__setup__()
        cls._order.insert(0, ('sequence', 'ASC'))

    @staticmethod
    def order_sequence(tables):
        table, _ = tables[None]
        return [table.sequence == None, table.sequence]

    @fields.depends('product', 'uom')
    def on_change_product(self):
        if self.product:
            if (not self.uom
                    or self.uom.category != self.product.default_uom.category):
                zero_cost_price = False
                self.name = self.product.rec_name
                if hasattr(self.product, 'may_belong_to_party'):
                    self.party_stock = self.product.may_belong_to_party
                    if self.product.may_belong_to_party:
                        zero_cost_price = True
                self.uom = self.product.default_uom.id
                self.product_cost_price = self.product.cost_price
                if zero_cost_price:
                    self.cost_price = Decimal(0)
                else:
                    self.cost_price = self.product.cost_price
        else:
            self.name = None
            self.party_stock = False
            self.uom = None
            self.product_cost_price = None

    @fields.depends('product')
    def on_change_with_product_uom_category(self, name=None):
        if self.product:
            return self.product.default_uom_category.id

    @fields.depends('uom')
    def on_change_with_uom_digits(self, name=None):
        if self.uom:
            return self.uom.digits
        return 2

    @fields.depends('party_stock', 'cost_price', 'product', 'uom')
    def on_change_party_stock(self):
        UoM = Pool().get('product.uom')

        if self.party_stock:
            self.cost_price = Decimal(0)
            return
        if not self.cost_price and self.product and self.uom:
            cost = UoM.compute_price(self.product.default_uom,
                self.product.cost_price, self.uom)
            self.cost_price = round_price(cost)

    @fields.depends('product', 'uom', 'cost_price')
    def on_change_with_cost_price(self):
        UoM = Pool().get('product.uom')

        if (not self.product or not self.uom
                or (self.cost_price != None
                    and self.cost_price != self.product.cost_price)):
            cost = self.cost_price
        else:
            cost = UoM.compute_price(self.product.default_uom,
                self.product.cost_price, self.uom)
        if cost:
            return round_price(cost)
        return cost

    @fields.depends('product', 'uom')
    def on_change_with_product_cost_price(self):
        UoM = Pool().get('product.uom')
        if not self.product:
            return
        if not self.uom:
            cost = self.product.cost_price
        else:
            cost = UoM.compute_price(self.product.default_uom,
                self.product.cost_price, self.uom)
        return round_price(cost or 0)

    def get_plan(self):
        if self.plan:
            return self.plan
        elif self.parent:
            return self.parent.get_plan()

    def get_unit_cost(self, name):
        unit_cost = self.total_cost
        plan = self.get_plan()
        if unit_cost and plan and plan.quantity:
            unit_cost /= Decimal(str(plan.quantity))
        return round_price(unit_cost or 0)

    def get_total_cost(self, name, round=True):
        if not self.cost_price:
            return Decimal(0)
        # Quantity is the quantity of this line for all plan's quantity
        quantity = self.quantity
        line = self
        while quantity and line.parent:
            quantity *= line.parent.quantity
            line = line.parent
        if not quantity:
            return Decimal(0)

        total_cost = Decimal(str(quantity)) * self.cost_price
        if not round:
            return total_cost
        return round_price(total_cost or 0)

    @classmethod
    def validate(cls, lines):
        super().validate(lines)
        cls._validate_plan_parent(lines)

    @classmethod
    def _validate_plan_parent(cls, lines):
        for line in lines:
            if ((line.parent and line.plan) or (not line.parent and not line.plan)):
                raise ValidationError(gettext(
                    'product_cost_plan.msg_product_line_plan_parent',
                        line=line.rec_name))


class CreateBomStart(ModelView):
    'Create BOM Start'
    __name__ = 'product.cost.plan.create_bom.start'

    name = fields.Char('Name', required=True)
    plan = fields.Many2One('product.cost.plan', 'Cost Plan', required=True)
    scale = fields.Many2One('product.cost.plan.scale', 'Scale', required=True,
        domain=[
            ('plan', '=', Eval('plan')),
            ])


class CreateBom(Wizard):
    'Create BOM'
    __name__ = 'product.cost.plan.create_bom'

    start = StateView('product.cost.plan.create_bom.start',
        'product_cost_plan.create_bom_start_view_form', [
            Button('Cancel', 'end', 'tryton-cancel'),
            Button('Ok', 'bom', 'tryton-ok', True),
            ])
    bom = StateAction('production.act_bom_list')

    def default_start(self, fields):
        pool = Pool()
        CostPlan = pool.get('product.cost.plan')
        plan = CostPlan(Transaction().context.get('active_id'))
        return {
            'name': plan.rec_name,
            'plan': plan.id,
            }

    def do_bom(self, action):
        pool = Pool()
        CostPlan = pool.get('product.cost.plan')
        plan = CostPlan(Transaction().context.get('active_id'))
        bom = plan.create_bom(self.start.name, self.start.scale)
        data = {
            'res_id': [bom.id]
            }
        action['views'].reverse()
        return action, data
