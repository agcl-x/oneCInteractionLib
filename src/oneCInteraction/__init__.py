from .connection import Connection
from .errors import OneCError, ReadOnlyError, NotFoundError, ValidationError
from .structures import (
    Nomenclature,
    Variety,
    Price,
    Characteristic,
    Property,
    Group,
    Category,
    Customer,
    OrderItem,
    Order,
    DiscountGroup,
    WriteResult
)

__all__ = [
    'Connection',
    'OneCError',
    'ReadOnlyError',
    'NotFoundError',
    'ValidationError',
    'Nomenclature',
    'Variety',
    'Price',
    'Characteristic',
    'Property',
    'Group',
    'Category',
    'Customer',
    'OrderItem',
    'Order',
    'DiscountGroup',
    'WriteResult'
]
