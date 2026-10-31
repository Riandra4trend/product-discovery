"""The contract between an interpreter (language model or rules) and the deterministic engine.

An interpretation holds only what the customer *said*: measurements in their own words, wanted
quantities and limits. It never holds a product choice the customer did not make, a price or a
total; code derives those from the catalog.
"""

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from paperlane.catalog import Vocabulary


class Attributes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: str | None = Field(
        default=None,
        description="Paper size in the customer's words, e.g. 'A4', 'letter', '8.5x11 in'.",
    )
    weight: str | None = Field(
        default=None, description="Exact paper weight with its unit, e.g. '80gsm' or '24 lb'."
    )
    min_weight: str | None = Field(
        default=None, description="Lower weight bound with unit ('at least 160gsm' -> '160gsm')."
    )
    max_weight: str | None = Field(default=None, description="Upper weight bound with unit.")
    finish: str | None = Field(
        default=None, description="Surface finish: gloss, matte, uncoated, smooth, laid, silk."
    )
    paper_colour: str | None = Field(
        default=None,
        description="Colour of the paper itself, e.g. 'white', 'pastel blue'. Not print colour.",
    )
    sides: Literal["single", "double"] | None = Field(
        default=None, description="Printed sides. 4/0 and 1/0 are single; 4/4 and 1/1 double."
    )
    colour_mode: Literal["full_colour", "black_and_white"] | None = Field(
        default=None, description="Print colour. 4/x is full colour; 1/x is black and white."
    )
    brand: str | None = Field(default=None, description="Brand name, if the customer named one.")
    terms: list[str] = Field(
        default_factory=list,
        description="Other product words to match, e.g. 'recycled', 'photo'.",
    )


class Quantity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: int = Field(description="A positive whole number.")
    unit: Literal["pack", "sheet"] = Field(
        description="'pack' for packs or reams of paper and packs of 100 printed flyers; "
        "'sheet' for single sheets, flyers, copies, prints or pieces."
    )


class Amount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thb: float = Field(description="Amount in Thai baht.")
    includes_vat: bool | None = Field(
        default=None,
        description="true if the customer said VAT is included, false if excluded, "
        "null if they did not say.",
    )


class RequestedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str | None = Field(
        default=None,
        description="A catalog category id when the customer clearly wants that kind of product; "
        "'paper' for plain paper of no particular category; the customer's own words for a "
        "product type the catalog does not list (e.g. 'envelopes'); null when unclear.",
    )
    sku: str | None = Field(
        default=None,
        description="Item code the customer named, or picked from options shown to them.",
    )
    required: Attributes = Field(
        default_factory=Attributes, description="Requirements the customer stated."
    )
    preferred: Attributes = Field(
        default_factory=Attributes,
        description="Soft wishes only ('ideally', 'if possible', 'prefer').",
    )
    quantity: Quantity | None = None
    max_price_per_pack: Amount | None = Field(
        default=None, description="Most the customer will pay per pack, e.g. 'under 250 a pack'."
    )
    prefer_heavier: bool = Field(
        default=False,
        description="True when the customer wants thick, heavy or premium stock, not the cheapest.",
    )


class Interpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: Literal["shopping", "other"] = Field(
        description="'shopping' for product, price or quote requests; 'other' for anything else."
    )
    items: list[RequestedItem] = Field(
        default_factory=list,
        description="Every item the customer currently wants, including earlier items that "
        "still apply.",
    )
    budget: Amount | None = Field(default=None, description="Total order budget, if stated.")
    clarification: str | None = Field(
        default=None,
        description="A question for the customer, only when their wording cannot be interpreted "
        "(e.g. an unknown unit such as 'boxes'). Never ask about options the catalog can answer.",
    )


class ConversationTurn(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["customer", "assistant"]
    text: str


class PresentedOption(BaseModel):
    """An option shown to the customer last turn. ``label`` is built from typed fields only."""

    model_config = ConfigDict(frozen=True)

    item_index: int
    sku: str
    label: str


class InterpreterContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    previous: Interpretation | None = None
    presented: tuple[PresentedOption, ...] = ()
    history: tuple[ConversationTurn, ...] = ()
    vocabulary: Vocabulary


class InterpreterError(RuntimeError):
    """The interpreter could not produce a valid interpretation (API failure, refusal, schema)."""


class Interpreter(Protocol):
    name: str

    def interpret(self, message: str, context: InterpreterContext) -> Interpretation: ...
