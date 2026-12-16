"""The test CA must work with strict OpenSSL defaults on native Linux."""

import ssl

from qualification_postgres import certificates


def test_disposable_server_and_client_certificates_pass_strict_mutual_tls(tmp_path):
    certificates(tmp_path)
    ca = tmp_path / "ca.pem"
    client = ssl.create_default_context(cafile=str(ca))
    client.verify_flags |= ssl.VERIFY_X509_STRICT
    client.load_cert_chain(tmp_path / "client.pem", tmp_path / "client-key.pem")
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.verify_flags |= ssl.VERIFY_X509_STRICT
    server.verify_mode = ssl.CERT_REQUIRED
    server.load_verify_locations(cafile=str(ca))
    server.load_cert_chain(tmp_path / "server/server.pem", tmp_path / "server/server-key.pem")
    client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    peers = (client.wrap_bio(client_in, client_out, server_hostname="localhost"),
             server.wrap_bio(server_in, server_out, server_side=True))
    ready = set()
    for _ in range(12):
        for index, peer in enumerate(peers):
            if index in ready:
                continue
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                continue
            ready.add(index)
        if len(ready) == len(peers):
            break
        server_in.write(client_out.read())
        client_in.write(server_out.read())
    assert ready == {0, 1}
    assert all(peer.getpeercert(binary_form=True) for peer in peers)
