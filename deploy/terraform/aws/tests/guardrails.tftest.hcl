# Runs against a mocked AWS provider: no credentials, no account, no API calls, nothing created.
# Every run is `command = plan`. Never change one to apply without removing the mock deliberately.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111111111111" }
  }

  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }

  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

run "defaults_are_private_and_protected" {
  command = plan

  assert {
    condition     = aws_eks_cluster.main.vpc_config[0].endpoint_public_access == false
    error_message = "The Kubernetes API must be private by default."
  }

  assert {
    condition     = aws_eks_cluster.main.access_config[0].bootstrap_cluster_creator_admin_permissions == false
    error_message = "Cluster access must be granted explicitly."
  }

  assert {
    condition     = aws_db_instance.main.publicly_accessible == false
    error_message = "The database must not be public."
  }

  assert {
    condition     = aws_db_instance.main.storage_encrypted && aws_db_instance.main.manage_master_user_password
    error_message = "The database must be encrypted, with an AWS-managed administrator password."
  }

  assert {
    condition     = aws_db_instance.main.deletion_protection && !aws_db_instance.main.skip_final_snapshot
    error_message = "The database must be protected from deletion and keep a final snapshot."
  }

  assert {
    condition     = one([for p in aws_db_parameter_group.main.parameter : p.value if p.name == "rds.force_ssl"]) == "1"
    error_message = "Database connections must use TLS."
  }

  assert {
    condition     = aws_launch_template.node.metadata_options[0].http_tokens == "required" && aws_launch_template.node.metadata_options[0].http_put_response_hop_limit == 1
    error_message = "Pods must not be able to reach the node's credentials."
  }

  assert {
    condition     = alltrue([for r in aws_ecr_repository.main : r.image_tag_mutability == "IMMUTABLE"])
    error_message = "Image tags must be immutable."
  }

  assert {
    condition     = alltrue([for s in aws_subnet.public : s.map_public_ip_on_launch == false])
    error_message = "Nothing gets a public address by default."
  }

  assert {
    condition     = jsondecode(aws_eks_addon.vpc_cni.configuration_values).enableNetworkPolicy == "true"
    error_message = "NetworkPolicies must be enforced."
  }

  assert {
    condition     = length(aws_nat_gateway.main) == 2
    error_message = "One NAT gateway per zone by default."
  }
}

run "single_nat_gateway" {
  command = plan

  variables {
    single_nat_gateway = true
  }

  assert {
    condition     = length(aws_nat_gateway.main) == 1 && length(aws_route.private) == 2
    error_message = "Both private subnets must route through the one gateway."
  }
}

run "an_api_open_to_the_internet_is_refused" {
  command = plan

  variables {
    cluster_public_access_cidrs = ["0.0.0.0/0"]
  }

  expect_failures = [var.cluster_public_access_cidrs]
}

run "too_few_backups_are_refused" {
  command = plan

  variables {
    db_backup_retention_days = 1
  }

  expect_failures = [var.db_backup_retention_days]
}
