# Members and Cluster Access

**Settings > User Groups decides who is in an organization, and the organization decides which clusters its people reach. This page says where a new cluster goes, how a teammate asks for access to one, and what ends when a person leaves.**

## Availability

CMP 1.1.0 and later.

---

## Where a new cluster goes

The registration page has a **Belongs To** field. It says who will manage the cluster after registration.

| You are | What happens |
|---|---|
| The person who created the organization | It is filled in with your organization |
| A Partner of an organization somebody else created | You choose the organization or **Your account only** |
| A member | The cluster stays under your account unless you pick the organization |

**Your account only** keeps the cluster with you. It does not move when you later create an API key or join an organization. To hand it over, register it again into the organization or bind it there.

A server that is already registered is refused, also under another Cluster ID or another address of the same cluster. An Administrator can confirm that it is a different server.

## Ask for access to a registered cluster

When a teammate already registered the cluster, the page offers **Request Access**. The people who run that cluster answer in **Settings > User Groups > Access Requests**, and so can an Administrator. A request nobody answers ends after 14 days.

| Level | What the person can do |
|---|---|
| **View Only** | See the cluster and what is on it. No changes, no console, no terminal. Settings that can hold passwords are hidden, and so are the names of other people |
| **Full Access** | Everything a Partner of the organization can do. The person joins the organization as a Partner |

View Only can be raised to Full Access or removed at any time. When OrcaHub manages the organization, only one of its Partners can give Full Access. Orcastra sends the approval to OrcaHub, and the person gets access once OrcaHub lists them as a member.

## What ends when a person leaves

Removing a person from an organization, or taking their Partner role, ends more than their access to the dashboard. An API key or a cluster certificate stays only while its maker could still make it today.

| What they made | What happens |
|---|---|
| API key | It loses the clusters the person no longer reaches. A key with no cluster left is revoked |
| Certificate from My Keys | Removed from the cluster |
| View Only grants and open access requests | Ended when the Partner role is taken |
| Add-ons | Kept, because they belong to the organization |

This usually takes seconds. A cluster that does not answer is asked again until it does. User Groups lists what is still waiting.

!!! warning "Rotate shared keys first"
    A key belongs to the person who was last shown its secret. If an integration uses a key that a leaving colleague made, somebody who stays should choose **Rotate Secret** and update the integration before you remove the colleague.

The key that connects an organization to OrcaHub is kept, because sales and member sync would stop without it. User Groups names it until somebody else rotates it.

These cases end nothing:

- deleting an organization, or taking a cluster out of one,
- changing somebody's groups directly in Authentik instead of in User Groups,
- people who left before the upgrade to 1.1.0. Check their keys by hand once.

### Who may remove a Partner

| Organization | Who |
|---|---|
| Created in Orcastra | An Administrator, the person who created it, or the Partner themselves |
| Managed by OrcaHub | An Administrator, or a platform admin in OrcaHub |

Other Partners still add and remove members.

### When OrcaHub manages the members

A removal in Orcastra is sent to OrcaHub until it answers. Until then neither OrcaHub's member list nor a purchase lets the person back in. OrcaHub refuses to remove a Partner, a platform admin and somebody who still pays for something there. After five refusals OrcaHub's list wins, and User Groups says so.

A member who was added in Orcastra is not removed by OrcaHub's list. Remove them in Orcastra.

## One account per email address

The first sign-in after the upgrade ties each email address to one account at the identity provider. If another account later signs in with the same address, it is refused with a page that says the address first signed in with a different account.

This also happens when an account was deleted and created again. Check which account is the right one, then have an Administrator reset it in **Settings > User Groups**, on that person's row. The next sign-in is stored again.

If the identity provider was replaced and every account has a new identity, reset all of them from the backend:

```bash
docker exec orcastra-dashboard-backend python -m app.services.identity_binding reset --all
```

## Sign-in history

**Settings > Account** shows each person their own sign-ins with time, browser and address, and their recent activity. An Administrator sees everybody's last sign-in in User Groups. The history is kept for 365 days (`ACCOUNT_SIGN_IN_RETENTION_DAYS`). The address is only recorded when the dashboard runs behind a proxy with `FORWARD_CLIENT_IP_HEADERS=true`.
