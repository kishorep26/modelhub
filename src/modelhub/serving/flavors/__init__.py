"""A *flavor* knows how to load one kind of artifact and serve it behind typed schemas."""

from modelhub.serving.flavors.base import Flavor, LoadedModel
from modelhub.serving.flavors.car_price import CarPriceFlavor
from modelhub.serving.flavors.school_knn import SchoolKnnFlavor

FLAVORS: dict[str, Flavor] = {
    "car_price_rf": CarPriceFlavor(),
    "school_knn": SchoolKnnFlavor(),
}

__all__ = ["FLAVORS", "Flavor", "LoadedModel"]
