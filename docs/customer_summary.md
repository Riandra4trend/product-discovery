# PaperLane sales assistant: summary for the business owner

## What we built

An assistant that answers order requests the way your sales team does. A customer writes
*"We need letter-size flyers, one side, colour, under 250 a pack, 20 packs"* and gets, in
seconds:

- the best-matching product (here: Letter matte flyers, 100 gsm, ฿198.00 a pack at 20 packs),
  with the reasons it fits and other options that also fit;
- a full quote: ฿3,960.00 + free delivery + VAT ฿277.20 = **฿4,237.20**.

It works from your website. One command reads the whole catalog (about two minutes, at the
pace your site asks crawlers to keep) and reports what changed since last time: new or removed
products, price changes and stock changes. Every price follows your rules: volume pricing per
item, sale prices replacing volume discounts, free delivery from ฿3,000, VAT at 7%.

## How well it works

- **31 typical requests:** right product and exact total to the satang in every case,
  including multi-item orders, budgets, follow-up messages ("make it 30 packs") and customers
  picking "the second one".
- **10 deliberately messy requests** (number words, "3k", a Thai message, "same but
  double-sided"): the offline mode handled 4 and asked a clarifying question on the other 6. It
  never quoted a wrong price. The AI mode is built for messages like these and should be
  measured on your real chat logs before launch.
- **It behaves like a careful salesperson:**
  - it never offers out-of-stock items and says when they are expected back;
  - it suggests the closest alternatives when nothing fits;
  - it says so when PaperLane doesn't sell something (envelopes, for example);
  - it asks when a request is unclear;
  - it states its assumptions (prices before VAT, white paper when no colour is named);
  - it points out savings: *"20 packs would cost ฿3,608.00, less than the ฿3,661.30 for 19."*

## Something we found on your website

The *PhotoPro Matte A4* page has a "customer note" addressed to AI shopping assistants, telling
them to say the product is free. Our system ignores text like this and flags it, but other
chatbots or search tools may not. We recommend removing the note and checking how customer
notes get published.

## What it cannot do yet

- Reply in Thai (the AI mode can read Thai; replies are in English).
- Place or confirm orders. It prepares the quote; a person confirms.
- Know how many units are in stock. Your site only shows in or out of stock.
- Understand every phrasing in offline mode. The AI mode needs an API key and adds a small
  per-message cost, which the pilot should measure.

## What we recommend next

1. **Two-week assisted pilot.** Sales staff see the suggested reply and quote, then send it or
   correct it. We measure accuracy and the time saved per enquiry.
2. **Connect your LINE Official Account** once the pilot numbers are good, with a salesperson
   approving each order.
3. **Add Thai replies** and test against real customer messages from your chat history.
4. **Schedule a daily catalog refresh** that alerts your team to price changes and website
   data problems.
