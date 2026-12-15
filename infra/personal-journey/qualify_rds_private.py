"""Qualify RDS PostgreSQL in private subnets through the owned EC2 access path."""

from argparse import ArgumentParser
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import signal
from types import SimpleNamespace
from uuid import uuid4

from botocore.exceptions import ClientError
import httpx
from psycopg.conninfo import make_conninfo

from aws_direct_trial import ACCOUNT, REGION, SDK, TAG, AWSPeer, wait_for
from aws_native_trial import aws_trial_role_lock
from gcp_rke2_canary import daemon, reserve, vm_ssh
from gcp_trial_source import CLIENT_USER, save, stop
from managed_db_qualification import qualify_local_destination
from sova.adapters.kubernetes.https import private_text


_SCOPE = "personal-private-rds-postgres"
_CA_URL = f"https://truststore.pki.rds.amazonaws.com/{REGION}/{REGION}-bundle.pem"
_DB_CLASS = "db.t4g.micro"
_RESOURCE_ARNS = {"DBInstances": ("DBInstanceArn", "db"), "DBSubnetGroups": ("DBSubnetGroupArn", "subgrp"),
                  "DBParameterGroups": ("DBParameterGroupArn", "pg")}


class PrivateRds:
    def __init__(self, directory, run_id):
        self.peer = AWSPeer(directory, run_id, "default")
        self.directory, self.run_id = directory, run_id
        self.rds = self.peer.session.client("rds", config=SDK)
        self.ec2 = self.peer.ec2
        self.name = "sova-private-rds-" + run_id
        self.tags = [{"Key": TAG, "Value": run_id}, {"Key": "Name", "Value": self.name}]

    def _get(self, read, key, missing, **params):
        try:
            row, = read(**params)[key]
        except ClientError as error:
            if error.response["Error"]["Code"] in missing:
                return None
            raise
        field, kind = _RESOURCE_ARNS[key]
        arn = row.get(field)
        if arn != f"arn:aws:rds:{REGION}:{ACCOUNT}:{kind}:{self.name}":
            raise RuntimeError("RDS resource identity differs from this run")
        tags = self.rds.list_tags_for_resource(ResourceName=arn)["TagList"]
        if any(tag not in tags for tag in self.tags):
            raise RuntimeError("RDS resource does not belong to this run")
        return row

    def instance(self):
        return self._get(self.rds.describe_db_instances, "DBInstances", {"DBInstanceNotFound"},
                         DBInstanceIdentifier=self.name)

    def subnet_group(self):
        return self._get(self.rds.describe_db_subnet_groups, "DBSubnetGroups", {"DBSubnetGroupNotFoundFault"},
                         DBSubnetGroupName=self.name)

    def parameter_group(self):
        return self._get(self.rds.describe_db_parameter_groups, "DBParameterGroups", {"DBParameterGroupNotFound"},
                         DBParameterGroupName=self.name)

    def preflight(self):
        service_role = self.peer.iam.get_role(RoleName="AWSServiceRoleForRDS")["Role"]
        if service_role["Path"] != "/aws-service-role/rds.amazonaws.com/":
            raise RuntimeError("Existing AWS RDS service identity required")
        image = self.peer.preflight()
        options = self.rds.get_paginator("describe_orderable_db_instance_options")
        available = (row for page in options.paginate(Engine="postgres", DBInstanceClass=_DB_CLASS)
                     for row in page["OrderableDBInstanceOptions"])
        versions = {row["EngineVersion"] for row in available if row.get("Vpc") and row.get("StorageType") == "gp3"
                    and re.fullmatch(r"17\.[0-9]+", row["EngineVersion"])}
        if (not versions or any(self.peer.inventory().values()) or
                any(read() is not None for read in (self.instance, self.subnet_group, self.parameter_group))):
            raise RuntimeError("Fresh private RDS names and a PostgreSQL 17 gp3 offering are required")
        return image, max(versions, key=lambda version: int(version.split(".")[1]))

    def provision(self, image, version, password):
        relay, endpoint = self.peer.provision(image, managed_database=True)
        vm, = [row for row in self.peer.instances() if row["InstanceId"] == relay]
        vpc = vm["VpcId"]
        zones = sorted(zone["ZoneName"] for zone in self.ec2.describe_availability_zones(
            Filters=[{"Name": "state", "Values": ["available"]}])["AvailabilityZones"]
            if zone["RegionName"] == REGION and zone.get("ZoneType", "availability-zone") == "availability-zone")
        if len(zones) < 2:
            raise RuntimeError("RDS needs two distinct regional subnet zones")
        table = self.ec2.create_route_table(VpcId=vpc, TagSpecifications=self.peer.tags("route-table"))[
            "RouteTable"]["RouteTableId"]
        subnets = []
        for zone, cidr in zip(zones, ("10.239.91.16/28", "10.239.91.32/28")):
            subnet = self.ec2.create_subnet(VpcId=vpc, CidrBlock=cidr, AvailabilityZone=zone,
                                            TagSpecifications=self.peer.tags("subnet"))["Subnet"]["SubnetId"]
            self.ec2.associate_route_table(SubnetId=subnet, RouteTableId=table)
            subnets.append(subnet)
        relay_group, = vm["SecurityGroups"]
        database_group = self.ec2.create_security_group(GroupName=self.name, Description=self.name, VpcId=vpc,
            TagSpecifications=self.peer.tags("security-group"))["GroupId"]
        info, = self.ec2.describe_security_groups(GroupIds=[database_group])["SecurityGroups"]
        self.ec2.revoke_security_group_egress(GroupId=database_group, IpPermissions=info["IpPermissionsEgress"])
        for target, source, grant in ((database_group, relay_group["GroupId"], self.ec2.authorize_security_group_ingress),
                                      (relay_group["GroupId"], database_group, self.ec2.authorize_security_group_egress)):
            grant(GroupId=target, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 5432, "ToPort": 5432,
                                                  "UserIdGroupPairs": [{"GroupId": source}]}])
        self.rds.create_db_subnet_group(DBSubnetGroupName=self.name, DBSubnetGroupDescription=self.name,
                                        SubnetIds=subnets, Tags=self.tags)
        self.rds.create_db_parameter_group(DBParameterGroupName=self.name, DBParameterGroupFamily="postgres17",
                                           Description=self.name, Tags=self.tags)
        self.rds.modify_db_parameter_group(DBParameterGroupName=self.name, Parameters=[
            {"ParameterName": "rds.force_ssl", "ParameterValue": "1", "ApplyMethod": "pending-reboot"}])
        self.rds.create_db_instance(DBInstanceIdentifier=self.name, DBInstanceClass=_DB_CLASS, Engine="postgres",
            EngineVersion=version, DBSubnetGroupName=self.name, DBParameterGroupName=self.name,
            MasterUsername="sova_owner", MasterUserPassword=password, StorageType="gp3", AllocatedStorage=20,
            StorageEncrypted=True, PubliclyAccessible=False, VpcSecurityGroupIds=[database_group],
            MultiAZ=False, BackupRetentionPeriod=0, DeletionProtection=False, AutoMinorVersionUpgrade=False,
            CACertificateIdentifier="rds-ca-rsa2048-g1", CopyTagsToSnapshot=False, Tags=self.tags)
        row = wait_for(self.instance, lambda pending: pending is not None and pending["DBInstanceStatus"] == "available",
                       seconds=1500)
        route, = self.ec2.describe_route_tables(RouteTableIds=[table])["RouteTables"]
        if ({entry.get("SubnetId") for entry in route["Associations"]} != set(subnets)
                or not all(entry.get("GatewayId") == "local" for entry in route["Routes"])
                or {subnet["SubnetIdentifier"] for subnet in row["DBSubnetGroup"]["Subnets"]} != set(subnets)
                or row["DBSubnetGroup"]["VpcId"] != vpc or row["PubliclyAccessible"] is not False
                or row["StorageEncrypted"] is not True or row["EngineVersion"] != version
                or row["BackupRetentionPeriod"] != 0 or row["DeletionProtection"] is not False
                or {entry["VpcSecurityGroupId"] for entry in row["VpcSecurityGroups"]} != {database_group}
                or row["Endpoint"]["Port"] != 5432 or not row["Endpoint"]["Address"].endswith(f".{REGION}.rds.amazonaws.com")):
            raise RuntimeError("Managed PostgreSQL isolation does not match the private trial")
        return relay, endpoint, row["Endpoint"]["Address"]

    def cleanup(self, record):
        try:
            row = self.instance()
            if row is not None and row["DBInstanceStatus"] != "deleting":
                self.rds.delete_db_instance(DBInstanceIdentifier=self.name, SkipFinalSnapshot=True,
                                            DeleteAutomatedBackups=True)
            wait_for(self.instance, lambda row: row is None, seconds=900)
            record["db_instance_absent"] = True
        except Exception:
            record["db_instance_absent"] = False
        try:
            # The exact DB identifier parameter can raise NotFound after deletion.
            # A filtered listing still reports retained objects or an empty inventory.
            filters = [{"Name": "db-instance-id", "Values": [self.name]}]

            def empty(operation, key):
                pages = self.rds.get_paginator(operation).paginate(Filters=filters)
                return not any(page[key] for page in pages)

            automated_absent = empty("describe_db_instance_automated_backups", "DBInstanceAutomatedBackups")
            snapshots_absent = empty("describe_db_snapshots", "DBSnapshots")
            record["backups_absent"] = automated_absent and snapshots_absent
        except ClientError:
            record["backups_absent"] = False
        for name, reader, deleter, key in (
            ("subnet_group", self.subnet_group, self.rds.delete_db_subnet_group, "DBSubnetGroupName"),
            ("parameter_group", self.parameter_group, self.rds.delete_db_parameter_group, "DBParameterGroupName"),
        ):
            try:
                if reader() is not None:
                    deleter(**{key: self.name})
                wait_for(reader, lambda row: row is None, seconds=60)
                record[name + "_absent"] = True
            except Exception:
                record[name + "_absent"] = False
        try:
            state = self.peer.inventory()
            tables = self.ec2.describe_route_tables(Filters=self.peer.filters)["RouteTables"]
            for table in tables:
                if (table["VpcId"] not in state["vpc"] or any(assoc.get("Main") or assoc.get("SubnetId") not in state["subnet"]
                                                            for assoc in table["Associations"])):
                    raise RuntimeError("Refusing to change an unrelated route table")
                for assoc in table["Associations"]:
                    self.ec2.disassociate_route_table(AssociationId=assoc["RouteTableAssociationId"])
                self.ec2.delete_route_table(RouteTableId=table["RouteTableId"])
            record["relay_resources_absent"] = not any(self.peer.cleanup().values())
        except Exception:
            record["relay_resources_absent"] = False
        try:
            if record["temporary_role"]:
                self.peer.remove_temporary_role(record.get("temporary_role_id"))
            record["temporary_role_absent"] = not record["temporary_role"] or self.peer.get_eice_role() is None
        except Exception:
            record["temporary_role_absent"] = False
        self.peer.key.unlink(missing_ok=True)
        record["access_key_absent"] = not self.peer.key.exists()
        record["cleanup_verified"] = all(record[key] for key in ("db_instance_absent", "backups_absent", "subnet_group_absent",
            "parameter_group_absent", "relay_resources_absent", "temporary_role_absent", "access_key_absent"))


@contextmanager
def private_rds_session(trial, image, version, record):
    ca = trial.directory / "provider-ca.pem"
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=20) as client:
        response = client.get(_CA_URL)
        if response.status_code != 200 or not response.content.startswith(b"-----BEGIN CERTIFICATE-----"):
            raise RuntimeError("AWS RDS region CA could not be retrieved securely")
        ca.write_bytes(response.content)
    record["ca_sha256"] = sha256(ca.read_bytes()).hexdigest()
    password = uuid4().hex + uuid4().hex
    record.update(provisioning_started=True, temporary_role=trial.peer.get_eice_role() is None)
    save(trial.directory / "run.json", record)
    if record["temporary_role"]:
        record["temporary_role_id"] = trial.peer.prepare_temporary_role()
        save(trial.directory / "run.json", record)
    relay, endpoint, host = trial.provision(image, version, password)
    eice_port, target_port = reserve(2)
    base, ssh_target = vm_ssh(SimpleNamespace(directory=trial.directory), "private-rds", eice_port, CLIENT_USER,
                              trial.peer.key, trial.peer.host_key(relay, endpoint))
    eice = ["aws", "--profile", "default", "--region", REGION, "ec2-instance-connect", "open-tunnel",
            "--instance-id", relay, "--instance-connect-endpoint-id", endpoint, "--local-port", str(eice_port),
            "--remote-port", "22", "--max-tunnel-duration", "1200"]
    dsn = make_conninfo(host=host, hostaddr="127.0.0.1", port=target_port, user="sova_owner", password=password,
                        dbname="postgres", sslmode="verify-full", sslrootcert=str(ca), connect_timeout=7, gssencmode="disable")
    with ExitStack() as tunnel:
        tunnel.enter_context(daemon(eice, trial.directory / "eice.log", (eice_port,)))
        tunnel.enter_context(daemon([*base, "-N", "-L", f"127.0.0.1:{target_port}:{host}:5432", ssh_target],
                                    trial.directory / "private-rds.log", (target_port,)))
        yield dsn


def run_trial(trial, args, record):
    image, version = trial.preflight()
    record.update(preflight_passed=True, engine_version=version)
    if args.preflight_only:
        return
    with private_rds_session(trial, image, version, record) as dsn:
        qualify_local_destination(dsn, args.postgres_bin, trial.directory, record)


def main():
    os.umask(0o077)
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--postgres-bin", type=Path)
    parser.add_argument("--postgres-sha256")
    parser.add_argument("--initdb-sha256")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preflight-only", action="store_true")
    action.add_argument("--cleanup-only", action="store_true")
    args = parser.parse_args()
    output = args.artifacts.absolute()
    if args.cleanup_only:
        if (output.resolve(strict=True) != output or output.stat().st_uid != os.geteuid()
                or output.stat().st_mode & 0o077):
            raise ValueError("Cleanup requires the owner's private RDS run directory")
        record = json.loads(private_text(output / "run.json"))
        if (record.get("scope"), record.get("account"), record.get("provisioning_started")) != (_SCOPE, ACCOUNT, True):
            raise ValueError("Current account's private RDS trial receipt required")
    else:
        if not args.postgres_bin or not args.postgres_sha256 or not args.initdb_sha256:
            parser.error("Pinned local PostgreSQL and initdb binaries required")
        for name, digest in (("postgres", args.postgres_sha256), ("initdb", args.initdb_sha256)):
            if sha256((args.postgres_bin / name).read_bytes()).hexdigest() != digest:
                raise ValueError("Pinned native PostgreSQL host binaries required")
        output.mkdir(mode=0o700)
        record = {"scope": _SCOPE, "account": ACCOUNT, "run_id": uuid4().hex[:12], "started_at": datetime.now(UTC).isoformat(),
                  "provisioning_started": False, "handoff_passed": False, "cleanup_verified": False}
        save(output / "run.json", record)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    with (nullcontext() if args.preflight_only else aws_trial_role_lock()):
        trial = PrivateRds(output, record["run_id"])
        try:
            if not args.cleanup_only:
                run_trial(trial, args, record)
        finally:
            if record["provisioning_started"]:
                for sig in (signal.SIGINT, signal.SIGTERM):
                    signal.signal(sig, signal.SIG_IGN)
                trial.cleanup(record)
            record["completed_at"] = datetime.now(UTC).isoformat()
            save(output / "run.json", record)
    if not args.preflight_only and (not record["cleanup_verified"] or not args.cleanup_only and not record["handoff_passed"]):
        raise RuntimeError("Private RDS trial did not meet both handoff and cleanup criteria")


if __name__ == "__main__":
    main()
