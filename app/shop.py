"""Places a real order in the shop. This is the test that matters: can a customer buy something?"""

import os
import uuid

import httpx

URL = os.getenv("SHOP_URL", "http://frontend.shop:8080")
PRODUCT = os.getenv("SHOP_PRODUCT", "OLJCESPC7Z")


async def order(http: httpx.AsyncClient) -> tuple[bool, str]:
    user = str(uuid.uuid4())
    try:
        cart = await http.post(f"{URL}/api/cart", timeout=10, json={
            "userId": user, "item": {"productId": PRODUCT, "quantity": 1}})
        if not cart.is_success:
            return False, f"adding to the cart returned HTTP {cart.status_code}"
        # Test card number from the demo's own load generator.
        bought = await http.post(f"{URL}/api/checkout", timeout=10, json={
            "userId": user, "email": "copilot@example.com", "userCurrency": "USD",
            "address": {"streetAddress": "1 Test St", "zipCode": "94043", "city": "Test", "state": "CA",
                        "country": "United States"},
            "creditCard": {"creditCardNumber": "4432-8015-6152-0454", "creditCardExpirationMonth": 1,
                           "creditCardExpirationYear": 2039, "creditCardCvv": 672}})
        if bought.is_success and bought.json().get("orderId"):
            return True, "order placed"
        return False, f"checkout returned HTTP {bought.status_code}"
    except (httpx.HTTPError, ValueError) as error:
        return False, f"order failed: {type(error).__name__}"
