# Privacy Policy — MaintPro

**Status: draft for review. Not final legal text.**
Needs review by an Egyptian lawyer before publication, and every bracketed field must be filled in.

- Operator: [legal company name]
- Address: [address]
- Privacy contact: [privacy@…]
- Last updated: [date]
- Effective date: [date]

---

## 1. Scope

MaintPro is maintenance-company management software, delivered in two forms:

1. **Self-hosted / local:** the software runs on the customer's own device or server, and the
   database (a single SQLite file) stays there. We do not access that device or its data.
2. **Hosted:** the software runs on a server we set up (or a hosting provider we contract with),
   and the customer uses it through a browser.

This policy covers both.

## 2. Who is responsible

- **Company and customer records** (names, phone numbers, addresses, invoices, contracts, visit
  reports, photos, signatures) **belong to the customer** who uses the software. The customer is
  responsible for the lawfulness of collecting and using them, and decides who can see them.
- **Local version:** the customer is the sole controller. We neither process nor see that data.
- **Hosted version:** the customer is the controller; we act as a **processor**, storing data and
  running the software on the customer's behalf, only to operate the service.
- **Account data** (company name, user name, mobile number, hashed password) is processed so we
  can provide an account and help with recovery.

## 3. What data is involved

| Type | Contents | Entered by |
|---|---|---|
| Account | Company name, user name, mobile number, hashed password (PBKDF2), sessions | Customer |
| Operations | Customers, quotes, invoices, payments, contracts, visits, checklist items, visit photos, signatures, expenses, parts | Customer |
| Technical | Sign-in times, IP address, application error logs | Software, automatically |
| Payment | We do not store card numbers. Payments go through the payment channel agreed in the contract | Customer/provider |

Users must not enter sensitive data they do not need for maintenance work (health data, bank card
numbers, national ID numbers) unless they have a lawful basis to do so.

## 4. Why we use data

- To run the software and deliver the service (performance of the contract).
- Support and troubleshooting (legitimate interest; with the customer's consent on hosted plans).
- Important operational notices (updates, subscription expiry, service changes).
- Compliance with a valid legal request from a competent authority.

We do not sell data, do not use it for advertising, and do not use it to train models.

## 5. Backups and retention

- **Backups are the customer's responsibility.** The software can export a full backup; the
  customer is responsible for taking it regularly and keeping it somewhere else.
- **On free or low-cost hosting there is no guarantee of backups.** A server may stop, data may
  be lost, or an account may be suspended under the hosting provider's terms, without notice and
  without compensation. Keep your own copy of anything that matters.
- Some free hosting providers delete inactive accounts after a set period (for example 90 days of
  inactivity). If that happens, hosted data may be lost.
- In the local version, data stays on your device until you delete it.
- After a hosted subscription ends we keep the data for [period] days so you can export it, then
  delete it permanently.

## 6. Who can see data

- **Our team:** as few people as possible. Accessing a customer account for support requires the
  customer's permission first.
- **Hosting provider:** operates the server and can technically access files on it.
- **Optional integrations:** if the customer enables an external service (for example sending a
  recovery code over WhatsApp through CallMeBot, or the AI product-image feature), the data needed
  for that service is sent to its provider. These integrations are optional and stay off until
  configured.
- **Authorities:** where a court order or binding request from a competent authority applies, we
  comply to the extent the law requires.

## 7. Rights of the data subject

A data subject may ask what data is held about them, have it corrected, exported or erased, and
object to certain processing. Requests go to the customer (the account holder) as controller; we
assist in fulfilling them. Contact for our side: [email].

## 8. Security

- Passwords are stored hashed (PBKDF2-SHA256) and are never displayed.
- Sessions expire and close on inactivity.
- Hosted access must use HTTPS.
- **Your responsibility:** protect your number and password, and share invoice and quote links
  only with the right people (anyone holding a link can view that document).

## 9. Transfers outside Egypt

If you use a hosting or cloud provider with servers outside Egypt, your data may be stored abroad.
This happens within the limits of Egyptian law and without reducing the level of protection. If
that is not acceptable to you, use the local version.

## 10. Changes

If we make a material change, we notify the account holder a reasonable time before it takes
effect and update the "last updated" date.

## 11. Law and contact

This policy is governed by Egyptian law, together with the Personal Data Protection Law No. 151 of
2020 to the extent it applies. Disputes are settled amicably first, then before the competent
authorities in [governorate].

Questions or requests: [email] — [phone].

---

**Team note:** this draft is written for software that runs locally and on hosting. It needs a
lawyer's review before publication, the brackets filled in, a retention period after subscription
end, and a position on data stored outside Egypt.
