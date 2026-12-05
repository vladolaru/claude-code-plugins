"""Tests for the vendor/node_modules library-dep resolver."""

from hosts.resolvers.vendor import VendorResolver


def test_empty_when_no_vendor_or_node_modules(make_repo):
    repo = make_repo({"README.md": "# x"})
    result = VendorResolver().resolve(str(repo))
    assert result.entries == []


def test_vendor_and_node_modules_roots_detected_once_each(make_repo):
    repo = make_repo({
        "vendor/stripe/stripe-php/README.md": "",
        "node_modules/react/package.json": '{"name": "react", "version": "19.0.0"}',
        "node_modules/broken/package.json": "not-json",
    })

    result = VendorResolver().resolve(str(repo))

    assert [(e.name, e.path, e.kind, e.version) for e in result.entries] == [
        ("vendor", str(repo / "vendor"), "library-dep", None),
        ("node_modules", str(repo / "node_modules"), "library-dep", None),
    ]
