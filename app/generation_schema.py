from copy import deepcopy
from pydantic import BaseModel

def strict_json_schema(model: type[BaseModel]) -> dict:
    """Yandex requires every property to be required, including nested/defaulted fields."""
    schema = deepcopy(model.model_json_schema())

    def normalize(node):
        node.pop('default', None)
        if node.get('type') == 'object':
            properties = node.get('properties')
            if not isinstance(properties, dict):
                # Do not silently drop a dictionary's keys by closing its schema.
                raise ValueError('Use a name/value array for dynamically keyed generation objects')
            node['required'] = list(properties)
            node['additionalProperties'] = False
            for value in properties.values():
                normalize(value)
        for value in node.get('$defs', {}).values():
            normalize(value)
        if isinstance(node.get('items'), dict):
            normalize(node['items'])
        for keyword in ('anyOf', 'oneOf', 'allOf'):
            for value in node.get(keyword, []):
                normalize(value)

    normalize(schema)
    return schema
