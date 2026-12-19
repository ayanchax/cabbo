from fastapi import APIRouter, Query

from core.config import settings
from models.airport.airport_schema import AirportSchema
from services.airport_service import airport_matches_city, get_all_airports_configuration
from services.geography_service import lookup_region_by_code

router = APIRouter()


@router.get("/")
async def get_all_airports(
    city: str | None = Query(None, description="City whose airports appear first. This is ideally the city name sent from the client"),
    filter: bool = Query(
        False, description="Return only airports in the specified city, if provided."
    ),
) -> list[AirportSchema]:
    """Get serviceable airports."""
    config_store = settings.get_config_store()
    all_airports = get_all_airports_configuration(config_store=config_store)

    city_name = (city or "").strip()
    if not city_name:
        return all_airports

    region = lookup_region_by_code(config_store.geographies.regions, city_name)
    city_region_code = region.region_code if region else None

    def matches_city(airport: AirportSchema) -> bool:
        return airport_matches_city(airport, city_name, city_region_code)

    if filter:
        return [airport for airport in all_airports if matches_city(airport)]

    return sorted(all_airports, key=lambda airport: not matches_city(airport))
