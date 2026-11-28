variable "region" {
  description = "AWS region. The control plane is single-region (ADR-0006)."
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment name, used in resource names."
  type        = string
  default     = "staging"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,15}$", var.environment))
    error_message = "environment must be 2-16 characters: lowercase letters, digits and hyphens."
  }
}

variable "vpc_cidr" {
  description = "CIDR block of the VPC. A /16 is expected."
  type        = string
  default     = "10.0.0.0/16"
}

variable "availability_zones" {
  description = "At least two zones in the region."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b"]

  validation {
    condition     = length(var.availability_zones) >= 2 && length(var.availability_zones) <= 3
    error_message = "Give two or three availability zones."
  }
}

variable "single_nat_gateway" {
  description = "One NAT gateway instead of one per zone: cheaper, but a zone failure cuts outbound traffic."
  type        = bool
  default     = false
}

variable "kubernetes_version" {
  description = "EKS version. Check that it is still in standard support before applying."
  type        = string
  default     = "1.33"
}

variable "cluster_public_access_cidrs" {
  description = "Empty keeps the Kubernetes API private. Otherwise, the only ranges that may reach it."
  type        = list(string)
  default     = []

  validation {
    condition = alltrue([
      for c in var.cluster_public_access_cidrs : can(cidrhost(c, 0)) && !endswith(c, "/0")
    ])
    error_message = "Each entry must be a CIDR block, and none may be open to the whole internet."
  }
}

variable "cluster_admin_principal_arns" {
  description = "IAM role ARNs to make cluster administrators. The creator gets no implicit access."
  type        = list(string)
  default     = []
}

variable "node_instance_types" {
  description = "EC2 types of the worker nodes."
  type        = list(string)
  default     = ["t3.large"]
}

variable "node_count" {
  description = "Worker nodes: minimum, desired and maximum."
  type        = object({ min = number, desired = number, max = number })
  default     = { min = 2, desired = 2, max = 4 }
}

variable "db_engine_version" {
  description = "PostgreSQL major version."
  type        = string
  default     = "16"
}

variable "db_instance_class" {
  description = "RDS instance class."
  type        = string
  default     = "db.t4g.medium"
}

variable "db_allocated_storage_gb" {
  description = "Initial storage. It grows automatically to four times this."
  type        = number
  default     = 50
}

variable "db_multi_az" {
  description = "Keep a standby in a second zone."
  type        = bool
  default     = true
}

variable "db_backup_retention_days" {
  description = "Days of automated backups. Audit records live in this database."
  type        = number
  default     = 14

  validation {
    condition     = var.db_backup_retention_days >= 7 && var.db_backup_retention_days <= 35
    error_message = "Keep between 7 and 35 days of backups."
  }
}

variable "deletion_protection" {
  description = "Block accidental deletion of the database."
  type        = bool
  default     = true
}

variable "log_retention_days" {
  description = "Retention of cluster, flow and database logs in CloudWatch."
  type        = number
  default     = 90
}
