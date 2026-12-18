"""Provision and dispose a run-scoped EC2 peer for direct AWS and GCP qualification."""

from base64 import b64decode
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from gcp_rke2_canary import daemon, vm_ssh, vm_workload
from gcp_trial_source import BOOTSTRAP, CLIENT_USER

REGION = "ap-northeast-2"
ACCOUNT = "265233844540"
DEBIAN_OWNER = "136693071363"
TAG = "sova-qualification"
CIDR = "10.239.91.0/28"
EICE_SERVICE = "ec2-instance-connect.amazonaws.com"
EICE_ROLE = "AWSServiceRoleForEC2InstanceConnect"
EICE_ROLE_PATH = f"/aws-service-role/{EICE_SERVICE}/"
SDK = Config(connect_timeout=5, read_timeout=15, retries={"total_max_attempts": 3, "mode": "standard"})
DEFAULT_INSTANCE_TYPE = "t3.small"
SUSTAINED_INSTANCE_TYPE = "c7i.large"


@contextmanager
def aws_trial_role_lock():
    """Coordinate ownership of the account-wide service-linked role on this host."""
    path = Path(tempfile.gettempdir()) / f"sova-native-aws-eice-{os.geteuid()}-{ACCOUNT}.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as owner:
        info = os.fstat(owner.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise RuntimeError("Expected a private AWS trial lock")
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another local AWS trial owns the shared EC2 access role") from None
        yield


def wait_for(read, accepted, *, seconds=180):
    deadline = time.monotonic() + seconds
    while True:
        value = read()
        if accepted(value):
            return value
        if time.monotonic() >= deadline:
            raise RuntimeError("Bounded AWS readback did not reach the expected state")
        time.sleep(3)


class AWSPeer:
    def __init__(self, directory, run_id, profile):
        if not re.fullmatch(r"[0-9a-f]{12}", run_id) or profile != "default":
            raise ValueError("Expected a fresh trial ID and the personal AWS profile")
        overrides = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_ENDPOINT_URL")
        if any(os.environ.get(key) for key in overrides) or any(key.startswith("AWS_ENDPOINT_URL_") for key in os.environ):
            raise ValueError("AWS credential and endpoint overrides must be unset")
        self.directory, self.run_id, self.profile = directory, run_id, profile
        self.name = f"sova-aws-gcp-{run_id}"
        self.session = boto3.Session(profile_name=profile, region_name=REGION)
        if self.session.client("sts", config=SDK).get_caller_identity()["Account"] != ACCOUNT:
            raise RuntimeError("Personal AWS account identity differs")
        self.ec2 = self.session.client("ec2", config=SDK)
        self.iam = self.session.client("iam", config=SDK)
        self.role_description = f"Disposable Sova direct cloud trial {run_id}"
        self.filters = [{"Name": "tag:" + TAG, "Values": [run_id]}]
        self.key = directory / "aws-ssh"

    def tags(self, *kinds):
        return [{"ResourceType": kind, "Tags": [{"Key": TAG, "Value": self.run_id},
                {"Key": "Name", "Value": self.name}]} for kind in kinds]

    def get_eice_role(self):
        try:
            role = self.iam.get_role(RoleName=EICE_ROLE)["Role"]
        except self.iam.exceptions.NoSuchEntityException:
            return None
        if role["Path"] != EICE_ROLE_PATH:
            raise RuntimeError("Unexpected EC2 Instance Connect service role path")
        return role

    def prepare_temporary_role(self):
        if self.get_eice_role() is not None:
            raise RuntimeError("Service role appeared after preflight, refusing to adopt it")
        created = self.iam.create_service_linked_role(
            AWSServiceName=EICE_SERVICE, Description=self.role_description)["Role"]
        role = wait_for(self.get_eice_role, bool, seconds=60)
        if role["RoleId"] != created["RoleId"] or role.get("Description") != self.role_description:
            raise RuntimeError("Temporary access role readback differs")
        return role["RoleId"]

    def remove_temporary_role(self, role_id):
        role = self.get_eice_role()
        if role is None:
            return
        if role.get("Description") != self.role_description or (role_id and role["RoleId"] != role_id):
            # Another session may have created the shared role after preflight.
            if role_id:
                raise RuntimeError("Refusing to delete the replaced service role")
            return
        try:
            task = self.iam.delete_service_linked_role(RoleName=EICE_ROLE)["DeletionTaskId"]
        except self.iam.exceptions.NoSuchEntityException:
            if self.get_eice_role() is None:
                return
            raise

        def deletion_status():
            try:
                return self.iam.get_service_linked_role_deletion_status(DeletionTaskId=task)["Status"]
            except self.iam.exceptions.NoSuchEntityException:
                # IAM may remove the role before the deletion task can be read.
                return "SUCCEEDED" if self.get_eice_role() is None else "IN_PROGRESS"

        result = wait_for(deletion_status, lambda state: state in ("SUCCEEDED", "FAILED"), seconds=180)
        if result != "SUCCEEDED":
            raise RuntimeError("Temporary IAM role deletion did not succeed")
        wait_for(self.get_eice_role, lambda current: current is None, seconds=30)

    def preflight(self):
        images = self.ec2.describe_images(Owners=[DEBIAN_OWNER], Filters=[
            {"Name": "name", "Values": ["debian-13-amd64-*"]},
            {"Name": "architecture", "Values": ["x86_64"]},
            {"Name": "state", "Values": ["available"]},
        ])["Images"]
        images = [image for image in images if re.fullmatch(r"debian-13-amd64-[0-9]{8}-[0-9]+", image["Name"])
                  and image.get("RootDeviceType") == "ebs" and not image.get("ProductCodes")]
        if not images:
            raise RuntimeError("Debian publisher's standard EC2 image is unavailable")
        return max(images, key=lambda image: image["CreationDate"])

    def instances(self):
        instances = self.ec2.describe_instances(Filters=[*self.filters, {
            "Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped", "shutting-down"],
        }])["Reservations"]
        return [instance for reservation in instances for instance in reservation["Instances"]]

    def inventory(self):
        api = self.ec2
        return {
            "instance": [instance["InstanceId"] for instance in self.instances()],
            "volume": [r["VolumeId"] for r in api.describe_volumes(Filters=self.filters)["Volumes"]],
            "endpoint": [r["InstanceConnectEndpointId"] for r in api.describe_instance_connect_endpoints(
                Filters=self.filters)["InstanceConnectEndpoints"] if r["State"] != "delete-complete"],
            "gateway": [r for r in api.describe_internet_gateways(Filters=self.filters)["InternetGateways"]],
            "subnet": [r["SubnetId"] for r in api.describe_subnets(Filters=self.filters)["Subnets"]],
            "security_group": [r["GroupId"] for r in api.describe_security_groups(Filters=self.filters)["SecurityGroups"]],
            "vpc": [r["VpcId"] for r in api.describe_vpcs(Filters=self.filters)["Vpcs"]],
        }

    def ready_endpoint(self, endpoint):
        try:
            rows = self.ec2.describe_instance_connect_endpoints(
                InstanceConnectEndpointIds=[endpoint], Filters=self.filters)["InstanceConnectEndpoints"]
        except ClientError as error:
            if error.response["Error"]["Code"] != "InvalidInstanceConnectEndpointId.NotFound":
                raise
            return None
        if not rows:
            return None
        if (len(rows) != 1 or rows[0]["InstanceConnectEndpointId"] != endpoint
                or rows[0].get("OwnerId") != ACCOUNT):
            raise RuntimeError("EC2 Instance Connect Endpoint identity differs")
        row = rows[0]
        if row["State"] == "create-in-progress":
            return None
        if row["State"] != "create-complete":
            raise RuntimeError("EC2 Instance Connect Endpoint did not reach its owned ready state")
        return row

    def provision(self, image, *, managed_database=False, instance_type=DEFAULT_INSTANCE_TYPE):
        api = self.ec2
        if instance_type not in (DEFAULT_INSTANCE_TYPE, SUSTAINED_INSTANCE_TYPE):
            raise ValueError("Unsupported disposable EC2 trial instance type")
        launch_options, subnet_options = {}, {}
        if instance_type == DEFAULT_INSTANCE_TYPE:
            launch_options["CreditSpecification"] = {"CpuCredits": "standard"}
        else:
            offerings = api.describe_instance_type_offerings(LocationType="availability-zone",
                Filters=[{"Name": "instance-type", "Values": [instance_type]}])["InstanceTypeOfferings"]
            zones = sorted(row["Location"] for row in offerings if row.get("InstanceType") == instance_type
                           and re.fullmatch(re.escape(REGION) + "[a-z]", row.get("Location", "")))
            if not zones:
                raise RuntimeError("The sustained CPU profile is not offered in the trial region")
            subnet_options["AvailabilityZone"] = zones[0]
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)],
                       timeout=10, check=True)
        key = self.key.with_suffix(".pub").read_text().strip().split()
        user_data = BOOTSTRAP.replace("RUN_ID", self.run_id).replace(
            "ssh-keygen -A", f"""systemd-run --unit=sova-trial-expiry --on-active=90min /usr/sbin/shutdown -h now
useradd --create-home --shell /bin/bash {CLIENT_USER}
install -d -m 0700 -o {CLIENT_USER} -g {CLIENT_USER} /home/{CLIENT_USER}/.ssh
printf '%s\\n' '{key[0]} {key[1]}' >/tmp/sova-public-key
install -m 0600 -o {CLIENT_USER} -g {CLIENT_USER} /tmp/sova-public-key /home/{CLIENT_USER}/.ssh/authorized_keys
printf '%s\\n' '{CLIENT_USER} ALL=(root) NOPASSWD: ALL' >/etc/sudoers.d/90-sova-qualification
chmod 0440 /etc/sudoers.d/90-sova-qualification
ssh-keygen -A""")
        vpc = api.create_vpc(CidrBlock="10.239.91.0/26" if managed_database else CIDR,
                             TagSpecifications=self.tags("vpc"))["Vpc"]["VpcId"]
        api.modify_vpc_attribute(VpcId=vpc, EnableDnsSupport={"Value": True})
        if managed_database:
            api.modify_vpc_attribute(VpcId=vpc, EnableDnsHostnames={"Value": True})
        subnet = api.create_subnet(VpcId=vpc, CidrBlock=CIDR,
                                   TagSpecifications=self.tags("subnet"), **subnet_options)["Subnet"]["SubnetId"]
        gateway = api.create_internet_gateway(TagSpecifications=self.tags("internet-gateway"))["InternetGateway"]["InternetGatewayId"]
        api.attach_internet_gateway(InternetGatewayId=gateway, VpcId=vpc)
        route = api.describe_route_tables(Filters=[{"Name": "vpc-id", "Values": [vpc]}])["RouteTables"]
        if len(route) != 1:
            raise RuntimeError("Expected one new VPC main route table")
        api.create_route(RouteTableId=route[0]["RouteTableId"], DestinationCidrBlock="0.0.0.0/0", GatewayId=gateway)
        groups = {}
        for kind in ("peer", "endpoint"):
            group = api.create_security_group(GroupName=f"{self.name}-{kind}", Description=self.name, VpcId=vpc,
                                              TagSpecifications=self.tags("security-group"))["GroupId"]
            egress = api.describe_security_groups(GroupIds=[group])["SecurityGroups"][0]["IpPermissionsEgress"]
            api.revoke_security_group_egress(GroupId=group, IpPermissions=egress)
            groups[kind] = group
        api.authorize_security_group_egress(GroupId=groups["peer"], IpPermissions=[
            {"IpProtocol": "tcp", "FromPort": port, "ToPort": port, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}
            for port in (80, 443)])
        api.authorize_security_group_egress(GroupId=groups["endpoint"], IpPermissions=[
            {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "UserIdGroupPairs": [{"GroupId": groups["peer"]}]}])
        api.authorize_security_group_ingress(GroupId=groups["peer"], IpPermissions=[
            {"IpProtocol": "tcp", "FromPort": 22, "ToPort": 22, "UserIdGroupPairs": [{"GroupId": groups["endpoint"]}]}])
        endpoint = api.create_instance_connect_endpoint(SubnetId=subnet, SecurityGroupIds=[groups["endpoint"]],
            PreserveClientIp=False, ClientToken=self.run_id, TagSpecifications=self.tags("instance-connect-endpoint")
        )["InstanceConnectEndpoint"]["InstanceConnectEndpointId"]
        endpoint_ready = wait_for(lambda: self.ready_endpoint(endpoint), bool, seconds=480)
        if (endpoint_ready["SubnetId"] != subnet or endpoint_ready["VpcId"] != vpc
                or endpoint_ready.get("PreserveClientIp") is not False
                or set(endpoint_ready["SecurityGroupIds"]) != {groups["endpoint"]}):
            raise RuntimeError("EC2 Instance Connect Endpoint binding differs from the owned network")
        instance = api.run_instances(ImageId=image["ImageId"], InstanceType=instance_type,
            MinCount=1, MaxCount=1, ClientToken=self.run_id, UserData=user_data,
            InstanceInitiatedShutdownBehavior="terminate",
            MetadataOptions={"HttpEndpoint": "enabled", "HttpTokens": "required", "HttpPutResponseHopLimit": 1},
            NetworkInterfaces=[{"SubnetId": subnet, "DeviceIndex": 0, "Groups": [groups["peer"]],
                                "AssociatePublicIpAddress": True, "DeleteOnTermination": True}],
            BlockDeviceMappings=[{"DeviceName": image["RootDeviceName"], "Ebs": {
                "DeleteOnTermination": True, "Encrypted": True, "VolumeSize": 12, "VolumeType": "gp3"}}],
            TagSpecifications=self.tags("instance", "volume"), **launch_options)["Instances"][0]["InstanceId"]
        def read_instance():
            records = [row for row in self.instances() if row["InstanceId"] == instance]
            return records[0] if records else None

        observed = wait_for(read_instance, lambda row: row is not None and row["State"]["Name"] == "running")
        if (observed["ImageId"] != image["ImageId"] or observed["InstanceType"] != instance_type
                or observed["VpcId"] != vpc
                or observed["SubnetId"] != subnet or observed.get("IamInstanceProfile")
                or observed["MetadataOptions"]["HttpTokens"] != "required"
                or {group["GroupId"] for group in observed["SecurityGroups"]} != {groups["peer"]}):
            raise RuntimeError("EC2 launch readback differs")
        actual = api.describe_security_groups(GroupIds=[groups["peer"]])["SecurityGroups"][0]["IpPermissions"]
        if (len(actual) != 1 or actual[0]["IpProtocol"] != "tcp"
                or (actual[0]["FromPort"], actual[0]["ToPort"]) != (22, 22)
                or [peer["GroupId"] for peer in actual[0]["UserIdGroupPairs"]] != [groups["endpoint"]]
                or any(actual[0][key] for key in ("IpRanges", "Ipv6Ranges", "PrefixListIds"))):
            raise RuntimeError("EC2 endpoint-only SSH policy readback differs")
        return instance, endpoint

    def host_key(self, instance, endpoint):
        def read():
            if not any(row["InstanceId"] == instance for row in self.instances()):
                raise RuntimeError("EC2 trial instance identity changed")
            if self.ready_endpoint(endpoint) is None:
                return None
            try:
                output = self.ec2.get_console_output(InstanceId=instance, Latest=True).get("Output", "")
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "IncorrectInstanceState":
                    raise
                return None
            if type(output) is not str:
                return None
            if "SOVA_GCP_" not in output:
                try:
                    output = b64decode("".join(output.split()), validate=True).decode(errors="replace")
                except ValueError:
                    return None
            if f"SOVA_GCP_PACKAGE_FAILED {self.run_id}" in output:
                raise RuntimeError("EC2 Debian package installation failed")
            match = re.search(rf"SOVA_GCP_HOSTKEY {self.run_id} (ssh-ed25519 [A-Za-z0-9+/=]+)\s", output)
            return match[1] if match and f"SOVA_GCP_PACKAGE_READY {self.run_id}" in output else None
        return wait_for(read, bool, seconds=480)

    def cleanup(self):
        api = self.ec2

        def remove():
            state = self.inventory()
            if state["instance"]:
                api.terminate_instances(InstanceIds=state["instance"])
            for endpoint in state["endpoint"]:
                rows = api.describe_instance_connect_endpoints(InstanceConnectEndpointIds=[endpoint],
                                                               Filters=self.filters)["InstanceConnectEndpoints"]
                if rows and rows[0]["State"] not in ("delete-in-progress", "delete-complete"):
                    api.delete_instance_connect_endpoint(InstanceConnectEndpointId=endpoint)
            if state["instance"] or state["endpoint"]:
                return state
            for volume in state["volume"]:
                api.delete_volume(VolumeId=volume)
            for gateway in state["gateway"]:
                for attachment in gateway["Attachments"]:
                    if attachment["VpcId"] not in state["vpc"]:
                        raise RuntimeError("Refusing to detach a gateway from an unowned VPC")
                    api.detach_internet_gateway(InternetGatewayId=gateway["InternetGatewayId"], VpcId=attachment["VpcId"])
                api.delete_internet_gateway(InternetGatewayId=gateway["InternetGatewayId"])
            for subnet in state["subnet"]:
                api.delete_subnet(SubnetId=subnet)
            for group in state["security_group"]:
                rules = api.describe_security_groups(GroupIds=[group])["SecurityGroups"][0]
                for key, revoke in (("IpPermissions", api.revoke_security_group_ingress),
                                    ("IpPermissionsEgress", api.revoke_security_group_egress)):
                    if rules[key]:
                        revoke(GroupId=group, IpPermissions=rules[key])
            for group in state["security_group"]:
                api.delete_security_group(GroupId=group)
            for vpc in state["vpc"]:
                api.delete_vpc(VpcId=vpc)
            return state

        def reconcile():
            try:
                return remove()
            except ClientError as exc:
                if exc.response["Error"]["Code"] not in {"DependencyViolation", "VolumeInUse", "IncorrectState",
                                                         "InvalidVolume.NotFound",
                                                         "InvalidInternetGatewayID.NotFound", "InvalidGroup.NotFound",
                                                         "InvalidInstanceConnectEndpointId.NotFound",
                                                         "InvalidVpcID.NotFound", "InvalidSubnetID.NotFound"}:
                    raise
                return self.inventory()
        return wait_for(reconcile, lambda state: not any(state.values()), seconds=300)

    @contextmanager
    def workload(self, config, side, instance, endpoint, port):
        base, target = vm_ssh(config, "ec2", port, CLIENT_USER, self.key, self.host_key(instance, endpoint))
        tunnel = ["aws", "--profile", self.profile, "--region", REGION, "ec2-instance-connect", "open-tunnel",
                  "--instance-id", instance, "--instance-connect-endpoint-id", endpoint,
                  "--local-port", str(port), "--remote-port", "22", "--max-tunnel-duration", "1200"]
        with daemon(tunnel, config.directory / "eice.log", (port,)):
            with vm_workload(config, side, "ec2", base, target):
                yield
