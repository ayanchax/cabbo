# Include all routers in endpoints

from fastapi import APIRouter

from api.v1.endpoints.admin import cab as cab_config_ep, fuel as fuel_config_ep
from api.v1.endpoints.admin.geography.geo_routes import router as geography_config_ep
from api.v1.endpoints.admin.pricing.pricing_routes import router as pricing_config_ep
from api.v1.endpoints import (
    airport as airport_ep,
    auth as auth_ep,
    company as company_ep,
    location as location_ep,
    geography as geography_ep,
    legal as legal_ep,
)
from api.v1.endpoints.customer import (
     customer as customer_ep,
    driver as driver_router,
)
from api.v1.endpoints.admin import (
    auth as admin_auth_ep,
    driver as admin_driver_ep,
    user as admin_user_ep,
    airport as admin_airport_ep,
    customer as admin_customer_ep,
    kyc_document_types as admin_kyc_document_types_ep,
    trip_type as admin_trip_type_ep,
    local_trip_package as admin_trip_package_ep,
    housekeeping as admin_housekeeping_ep,
    profile as admin_profile
)
from api.v1.endpoints.customer.trip import trip as trip_router
from api.v1.endpoints.admin.trip import trip as admin_trip_ep
from api.v1.endpoints.webhooks.razorpay import router as razorpay_webhook_router

router = APIRouter()
router.include_router(razorpay_webhook_router, prefix="/webhooks")
router.include_router(auth_ep.router, prefix="/auth", tags=["auth"])
router.include_router(customer_ep.router, prefix="/customer")
router.include_router(trip_router.router, prefix="/trips")
router.include_router(driver_router.router, prefix="/driver", tags=["driver-operations-for-customers"])
router.include_router(location_ep.router, prefix="/locations", tags=["locations"])
router.include_router(airport_ep.router, prefix="/airports", tags=["airports"])
router.include_router(geography_ep.router, prefix="/geography", tags=["geography"])
router.include_router(legal_ep.router, prefix="/legal", tags=["legal"])
router.include_router(company_ep.router, prefix="/company", tags=["company"])

router.include_router(admin_auth_ep.router, prefix="/admin/auth", tags=["admin-auth"])
router.include_router(
    admin_customer_ep.router, prefix="/admin/customers", tags=["admin-customers"]
)
router.include_router(
    admin_driver_ep.router, prefix="/admin/drivers", tags=["admin-drivers"]
)
router.include_router(admin_user_ep.router, prefix="/admin/users", tags=["admin-users"])

router.include_router(geography_config_ep, prefix="/admin/config/geography")
router.include_router(pricing_config_ep, prefix="/admin/config/pricing")
router.include_router(
    cab_config_ep.router, prefix="/admin/config/cab", tags=["admin-cab-configuration"]
)
router.include_router(
    fuel_config_ep.router,
    prefix="/admin/config/fuel",
    tags=["admin-fuel-configuration"],
)
router.include_router(
    admin_airport_ep.router,
    prefix="/admin/config/airport",
    tags=["admin-airport-configuration"],
)
router.include_router(
    admin_kyc_document_types_ep.router,
    prefix="/admin/config/kyc-document-types",
    tags=["admin-kyc-document-types-configuration"],
)


router.include_router(
    admin_trip_ep.router, prefix="/admin/trips"
)
router.include_router(
    admin_trip_type_ep.router,
    prefix="/admin/config/trip-types",
    tags=["admin-trip-type-configuration"],
)
router.include_router(
    admin_trip_package_ep.router,
    prefix="/admin/config/trip-packages",
    tags=["admin-trip-package-configuration"],
)

router.include_router(
    admin_housekeeping_ep.router,
    prefix="/admin/housekeeping",
    tags=["admin-housekeeping"],
)

router.include_router(
    admin_profile.router,
    prefix="/admin/profile",
    tags=["admin-profile"],
)

