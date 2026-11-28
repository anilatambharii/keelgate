output "cluster_name" {
  description = "EKS cluster name."
  value       = aws_eks_cluster.main.name
}

output "database_endpoint" {
  description = "Postgres host and port."
  value       = aws_db_instance.main.endpoint
}

output "database_admin_secret_arn" {
  description = "Secrets Manager entry holding the administrator password, for the one-time role bootstrap."
  value       = try(aws_db_instance.main.master_user_secret[0].secret_arn, null)
}

output "database_subnet_cidrs" {
  description = "Use as networkPolicy.databaseCidrs in the Helm chart."
  value       = [for s in aws_subnet.database : s.cidr_block]
}

output "repository_urls" {
  description = "Private image repositories."
  value       = { for k, r in aws_ecr_repository.main : k => r.repository_url }
}

output "secret_arns" {
  description = "Secret containers to fill before installing the chart."
  value       = { for k, s in aws_secretsmanager_secret.app : k => s.arn }
}
