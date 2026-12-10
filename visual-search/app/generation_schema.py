"""Provider-facing schemas are distinct from the public REST response models."""
from copy import deepcopy

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import DraftAnswer


class GeneratedAttribute(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=150)
    value: str = Field(max_length=1500)


class GeneratedDraftAnswer(DraftAnswer):
    """Closed-schema representation of the public, dynamically keyed attributes dictionary."""
    attributes: list[GeneratedAttribute] = Field(default_factory=list, max_length=30)

    @model_validator(mode='after')
    def unique_attributes(self):
        names = [item.name for item in self.attributes]
        if len(set(names)) != len(names):
            raise ValueError('Duplicate attribute names')
        return self

    def to_public(self) -> DraftAnswer:
        data = self.model_dump(exclude={'attributes'})
        data['attributes'] = {item.name: item.value for item in self.attributes}
        return DraftAnswer.model_validate(data)


def generation_model(model: type[BaseModel]) -> type[BaseModel]:
    return GeneratedDraftAnswer if model is DraftAnswer else model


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
