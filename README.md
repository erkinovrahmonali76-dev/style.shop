# BALLZONE

Telegram Mini App for daily reward spins, points wallet and a rewards shop.

## Deploy

This repository includes a Render Blueprint (`render.yaml`) that provisions a Python web service and PostgreSQL database. Set `BOT_TOKEN` and `ADMIN_IDS` in Render environment variables after creating the service.

## Rules

- One spin per user per Uzbekistan calendar day (Asia/Tashkent).
- Rewards: 1, 3, 6, 8, 10 points.
- Every fifth lifetime spin is guaranteed to award 10 points.
- Product redemption uses points; admins manage products and orders.

## Admin commands

- `/addproduct Nomi|Narxi_so'm|Ball|Soni|Rasm_URL`
- `/orders` — list recent orders
- `/approve ORDER_ID` — approve an order
- `/reject ORDER_ID` — reject an order and return points

Never commit bot tokens or database passwords. Configure them as Render environment variables.
