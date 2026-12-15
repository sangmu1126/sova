"""Independent probes for identity mapping obligations (IAM-01, IAM-06).

The migration adapter decides from two bulk listings. These probes decide the
other way round: for every source account they ask
the target for exactly the users that claim that source subject (an attribute
search), and then compare the one they find. A defect in the adapter's
listing or matching therefore does not repeat itself here.

* ``subject_mapping_unique`` - every enabled source account is claimed by
  exactly one target user; none is unclaimed or claimed twice.
* ``account_state_parity`` - each claimed pair agrees on username, e-mail,
  enabled and e-mail-verified state and group membership.

Each returns ``(passed, observation)`` with aggregate counts only.
"""

import re

from sova.adapters.keycloak_identity import SUBJECT, KeycloakAdmin, subject_attribute_admin_only
from sova.domain.contracts import ContractError


_SEARCHABLE_SUBJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}")
_CLAIM_LIMIT = 3


class IdentityMappingProbes:
    def __init__(self, *, source, target, bound=10_000):
        if not callable(getattr(source, "accounts", None)) or not isinstance(target,
                                                                              KeycloakAdmin):
            raise ContractError("A source directory and the target realm required")
        if type(bound) is not int or not 1 <= bound <= 1_000_000:
            raise ContractError("Bounded independent account inventory required")
        self.source, self.target, self.bound = source, target, bound

    def _claims(self, realm, subject):
        if type(subject) is not str or not _SEARCHABLE_SUBJECT.fullmatch(subject):
            raise ContractError("Source identity cannot be used in an exact Keycloak attribute query")
        rows = realm.get("/users", q=f"{SUBJECT}:{subject}", briefRepresentation="false",
                         exact="true", max=_CLAIM_LIMIT)
        if type(rows) is not list or len(rows) > _CLAIM_LIMIT or any(type(row) is not dict for row in rows):
            raise ContractError("Invalid independent identity claim response")
        claims = []
        for row in rows:
            attributes = row.get("attributes") or {}
            if type(attributes) is not dict:
                raise ContractError("Invalid independent identity claim attributes")
            subjects = attributes.get(SUBJECT, [])
            if type(subjects) is not list or any(type(value) is not str for value in subjects):
                raise ContractError("Invalid independent identity claim value")
            if subject in subjects:
                if subjects != [subject]:
                    raise ContractError("An identity claim has more than one source identity")
                claims.append(row)
        return claims, len(rows) == _CLAIM_LIMIT

    def _pairs(self):
        accounts = self.source.accounts(self.bound)
        if type(accounts) is not list or len(accounts) > self.bound:
            raise ContractError("Independent identity source inventory exceeds its bound")
        subjects = set()
        with self.target.session() as realm:
            if not subject_attribute_admin_only(realm.profile()):
                raise ContractError("Target identity claims must be protected by the realm")
            for account in accounts:
                subject = account.get("subject") if type(account) is dict else None
                if type(subject) is not str or subject in subjects:
                    raise ContractError("Invalid or repeated independent source account identity")
                subjects.add(subject)
                claims, incomplete = self._claims(realm, subject) if not account["federated"] else ([], True)
                yield realm, account, claims, incomplete

    def subject_mapping_unique(self):
        unclaimed = duplicated = incomplete = checked = 0
        for _, account, claims, limited in self._pairs():
            if limited:
                incomplete += 1
            if not account["enabled"] and not claims and not limited:
                continue  # a disabled source account need not exist at the target
            checked += 1
            unclaimed += not claims and not limited
            duplicated += len(claims) > 1
        return not any((unclaimed, duplicated, incomplete)) and checked > 0, {
            "probe": "subject_mapping_unique", "checked": checked,
            "unclaimed": unclaimed, "claimed_twice": duplicated, "incomplete": incomplete}

    def account_state_parity(self):
        differing = compared = incomplete = 0
        for realm, account, claims, limited in self._pairs():
            if limited or (len(claims) != 1 and (account["enabled"] or claims)):
                incomplete += 1
                continue
            if not claims:
                continue
            user = claims[0]
            compared += 1
            same = (user["username"] == account["username"]
                    and user.get("email") == account.get("email")
                    and user["enabled"] == account["enabled"]
                    and user.get("emailVerified", False) == account.get("emailVerified", False)
                    and realm.groups_of(user["id"]) == sorted(account["groups"]))
            differing += not same
        return not any((differing, incomplete)) and compared > 0, {"probe": "account_state_parity",
            "compared": compared, "differing": differing, "incomplete": incomplete}
