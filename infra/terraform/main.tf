# ==============================================================================
# AI Code Reviewer — AWS Infrastructure (Terraform)
# ==============================================================================
# Provisions the complete AWS cloud foundation inside one VPC (10.0.0.0/16):
#   1. Networking          : Multi-AZ VPC across 2 subnets (skips NAT GW to save ~$70/mo)
#   2. Compute (EKS v1.32) : Managed Kubernetes cluster + 2x t3.medium EC2 nodes + CI/CD access
#   3. Firewalls (SGs)     : Locks PostgreSQL (5432) & Redis (6379) strictly inside 10.0.0.0/16
#   4. Persistence & Queue : AWS RDS PostgreSQL 15 + AWS ElastiCache Redis 7.0
#   5. IAM Permissions     : Lets the in-cluster AWS Load Balancer Controller create real ALBs
#   6. Storage & Images    : S3 bucket for reports + 6 private ECR Docker registries
# ==============================================================================

# ------------------------------------------------------------------------------
# 0. Terraform Provider & AWS Account Lookup
# ------------------------------------------------------------------------------
terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.region
}

# Automatically fetches our AWS Account ID (used in the GitHub Actions IAM ARN below)
data "aws_caller_identity" "current" {}

# ------------------------------------------------------------------------------
# 1. VPC & Subnets (The Fenced Network — "Hotel & Rooms")
# ------------------------------------------------------------------------------
# Think of VPC = the fenced hotel (10.0.0.0/16), and Subnets = rooms inside two
# separate AWS datacenters (AZs) so if one datacenter fails, the app stays up.
module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 5.0"

  name = "${var.cluster_name}-vpc"
  cidr = "10.0.0.0/16" # Private IP pool (~65,536 IPs) reserved for this VPC

  azs            = ["${var.region}a", "${var.region}b"] # 2 physical AWS datacenters for high availability & ALB rules
  public_subnets = ["10.0.1.0/24", "10.0.2.0/24"]

  # Cost-saving staging decision: skip NAT Gateways (~$35/AZ = ~$70/mo savings).
  # EC2 nodes sit in public subnets with tight Security Groups so Pods can still call OpenAI & GitHub.
  # (In strict enterprise production with larger budget, enable private subnets + NAT Gateways.)
  enable_nat_gateway      = false
  enable_dns_hostnames    = true # Gives VPC instances private AWS DNS hostnames (needed by EKS & RDS)
  enable_dns_support      = true # Enables AWS VPC internal DNS resolution (e.g., resolving RDS endpoints)
  map_public_ip_on_launch = true # Auto-assigns public IP to EC2 nodes so they reach internet without NAT GW

  # Strips all rules from AWS's built-in default security group so nothing is accidentally left open
  manage_default_security_group  = true
  default_security_group_ingress = []
  default_security_group_egress  = []

  # Required discovery tags so the AWS Load Balancer Controller knows which subnets can host public ALBs
  public_subnet_tags = {
    "kubernetes.io/cluster/${var.cluster_name}" = "shared" # Allows EKS & ALB controller to share this subnet
    "kubernetes.io/role/elb"                    = "1"      # Marks subnet as eligible for public internet-facing ALBs
  }

  tags = {
    Environment = var.environment
  }
}

# ------------------------------------------------------------------------------
# 2. AWS EKS Cluster (Managed Kubernetes v1.32 + EC2 Worker Nodes)
# ------------------------------------------------------------------------------
module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 20.0"

  cluster_name    = var.cluster_name
  cluster_version = "1.32"

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.public_subnets

  # Allows kubectl (from our laptop & GitHub Actions) to reach the EKS API over HTTPS.
  # (In strict production, restrict public access CIDRs or use a VPN/bastion inside private subnets.)
  cluster_endpoint_public_access = true

  enable_cluster_creator_admin_permissions = true # Auto-grants kubectl admin rights to the AWS identity running Terraform

  # Maps our GitHub Actions CI/CD IAM Role to Kubernetes Cluster Admin permissions for deployments
  access_entries = {
    github-actions = {
      principal_arn = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/github-actions-ai-reviewer"
      policy_associations = {
        admin = {
          policy_arn = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = {
            type = "cluster" # Grants access across all Kubernetes namespaces (not just one)
          }
        }
      }
    }
  }

  # Extra firewall ports opened on the EKS worker EC2 nodes for Load Balancers & monitoring
  node_security_group_additional_rules = {
    # Grafana dashboard UI runs on port 3000
    ingress_nlb_grafana = {
      description = "Allow NLB to reach Grafana pod"
      protocol    = "tcp"
      from_port   = 3000
      to_port     = 3000
      type        = "ingress"
      cidr_blocks = ["0.0.0.0/0"]
    }
    # Incoming HTTP traffic & Load Balancer health checks on port 80
    ingress_nlb_http = {
      description = "Allow NLB health checks and HTTP traffic"
      protocol    = "tcp"
      from_port   = 80
      to_port     = 80
      type        = "ingress"
      cidr_blocks = ["0.0.0.0/0"]
    }
  }

  # Creates the EC2 Auto Scaling Group (worker servers where Kubernetes Pods run).
  # Free Plan-compatible sizing: each t3.small (2 vCPU / 2 GiB RAM, max 11 pods/node)
  # holds ~4-5 microservice Pods (~1.37 GiB allocatable RAM after EKS system overhead).
  # 3 nodes fit all 13 app Pods + CoreDNS + ALB controller; bump desired_size/max_size if adding Prometheus/Grafana.
  # Note: min_size/max_size sets the AWS ASG bounds; for automatic node scaling when HPA
  # creates Pending Pods, install Cluster Autoscaler or Karpenter inside EKS (Terraform doesn't run at runtime).
  eks_managed_node_groups = {
    default = {
      instance_types = ["t3.small"]

      min_size     = 2
      max_size     = 5
      desired_size = 3
    }
  }

  tags = {
    Environment = var.environment
  }
}

# ------------------------------------------------------------------------------
# 3. Security Groups (Virtual Firewalls Around PostgreSQL & Redis)
# ------------------------------------------------------------------------------
# Acts as a barrier between trusted internal VPC Pods and the outside internet.
resource "aws_security_group" "rds" {
  name        = "${var.cluster_name}-rds-sg"
  description = "Allow PostgreSQL access from within VPC"
  vpc_id      = module.vpc.vpc_id

  lifecycle {
    create_before_destroy = true # Builds replacement firewall before deleting old one (avoids downtime)
  }

  # INGRESS: Only services inside our VPC (10.0.0.0/16 — EKS Pods/Jobs) can connect on port 5432.
  # Everyone on the public internet is blocked at the firewall level.
  ingress {
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/16"]
  }

  # EGRESS: Standard Terraform outbound allow-all rule (AWS SGs are stateful, so replies to
  # Pod queries work without this, and publicly_accessible = false keeps RDS off the internet anyway).
  egress {
    from_port   = 0 # 0 + protocol "-1" is AWS shorthand for "all ports and all protocols"
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"] # Any destination IP
  }

  tags = {
    Environment = var.environment
  }
}

resource "aws_security_group" "elasticache" {
  name        = "${var.cluster_name}-redis-sg"
  description = "Allow Redis access from within VPC"
  vpc_id      = module.vpc.vpc_id

  lifecycle {
    create_before_destroy = true
  }

  # INGRESS: Only internal VPC Pods (webhook, webhook-worker, learner-worker) can reach Redis port 6379
  ingress {
    from_port   = 6379
    to_port     = 6379
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/16"]
  }

  # EGRESS: Standard Terraform outbound allow-all rule (matches AWS default SG behavior)
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Environment = var.environment
  }
}

# ------------------------------------------------------------------------------
# 4. Persistence & Message Queue (RDS PostgreSQL 15 & ElastiCache Redis 7.0)
# ------------------------------------------------------------------------------
# Subnet Group does NOT create a new subnet and is NOT the RDS connection URL—
# it just names the list of existing VPC subnets ("where RDS is allowed to live").
resource "aws_db_subnet_group" "main" {
  name       = "${var.cluster_name}-db-subnet" # AWS name for this subnet list (not used in DATABASE_URL)
  subnet_ids = module.vpc.public_subnets
}

# Managed PostgreSQL 15 database with 20GB SSD (stores pull_requests, findings, patterns).
resource "aws_db_instance" "postgres" {
  identifier          = "${var.cluster_name}-postgres" # AWS instance name & prefix of the RDS DNS endpoint URL
  engine              = "postgres"
  engine_version      = "15"
  instance_class      = "db.t3.micro"
  allocated_storage   = 20
  db_name             = "codereviewer" # Database created inside Postgres (the "/codereviewer" in DATABASE_URL)
  username            = "dbadmin"
  password            = var.db_password
  multi_az            = false # Single AZ only to save budget (set true in prod for automatic standby failover)
  publicly_accessible = false # Assigns ZERO public IP so RDS is only reachable inside VPC 10.0.0.0/16
  skip_final_snapshot = true  # Allows instant teardown on `terraform destroy` without a paid backup snapshot

  db_subnet_group_name   = aws_db_subnet_group.main.name # Places RDS inside the subnet list defined above
  vpc_security_group_ids = [aws_security_group.rds.id]

  tags = {
    Environment = var.environment
  }
}

# Tells ElastiCache which existing VPC subnets it can plug into (not a new subnet, and not inside EKS)
resource "aws_elasticache_subnet_group" "main" {
  name       = "${var.cluster_name}-cache-subnet" # Name for Redis's allowed VPC subnet list
  subnet_ids = module.vpc.public_subnets
}

# Separate AWS-managed Redis 7.0 cluster sitting inside the same VPC (locked by redis-sg).
# Holds Celery task queues ("webhook", "learning") in RAM so webhook answers GitHub in < 200ms.
resource "aws_elasticache_cluster" "redis" {
  cluster_id           = "${var.cluster_name}-redis" # AWS cluster name & prefix of the Redis DNS endpoint URL
  engine               = "redis"
  engine_version       = "7.0"
  node_type            = "cache.t3.micro"
  num_cache_nodes      = 1                # Single node in RAM (no read replicas)
  parameter_group_name = "default.redis7" # Default Redis 7 settings (in prod, set maxmemory-policy = noeviction)

  subnet_group_name  = aws_elasticache_subnet_group.main.name # Places Redis inside the subnet list above
  security_group_ids = [aws_security_group.elasticache.id]

  tags = {
    Environment = var.environment
  }
}

# ------------------------------------------------------------------------------
# 5. IAM Permissions for AWS Load Balancer Controller (ALB Creation)
# ------------------------------------------------------------------------------
# Grants the in-cluster AWS Load Balancer Controller permission to call AWS APIs
# to provision ALBs, target groups, and security groups when `ingress.yaml` is applied.
resource "aws_iam_policy" "lbc" {
  name        = "${var.cluster_name}-lbc-policy"
  description = "IAM policy for AWS Load Balancer Controller"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "elasticloadbalancing:*",
          "ec2:CreateSecurityGroup",
          "ec2:DeleteSecurityGroup",
          "ec2:AuthorizeSecurityGroupIngress",
          "ec2:RevokeSecurityGroupIngress",
          "ec2:AuthorizeSecurityGroupEgress",
          "ec2:RevokeSecurityGroupEgress",
          "ec2:Describe*",
          "ec2:CreateTags",
          "ec2:DeleteTags",
          "iam:CreateServiceLinkedRole",
          "cognito-idp:DescribeUserPoolClient",
          "acm:ListCertificates",
          "acm:DescribeCertificate",
          "wafv2:GetWebACL",
          "wafv2:GetWebACLForResource",
          "wafv2:AssociateWebACL",
          "wafv2:DisassociateWebACL",
          "shield:GetSubscriptionState",
          "shield:DescribeProtection",
          "shield:CreateProtection",
          "shield:DeleteProtection"
        ]
        Resource = "*"
      }
    ]
  })
}

# Attaches the LBC policy to the EKS worker node IAM role for staging simplicity
# (In strict production, swap to IRSA via OIDC so only the controller Pod holds these permissions)
resource "aws_iam_role_policy_attachment" "lbc" {
  policy_arn = aws_iam_policy.lbc.arn
  role       = module.eks.eks_managed_node_groups["default"].iam_role_name
}

# ------------------------------------------------------------------------------
# 6. AWS S3 Bucket & Private ECR Docker Repositories
# ------------------------------------------------------------------------------
# Object storage bucket reserved for large evaluation reports and logs (kept outside PostgreSQL)
# Suffix with AWS Account ID because S3 bucket names are globally unique across all AWS accounts.
resource "aws_s3_bucket" "reports" {
  bucket = "ai-code-reviewer-reports-${data.aws_caller_identity.current.account_id}"

  tags = {
    Environment = var.environment
  }
}

# Private in-region Docker repositories (1 per microservice/job) to avoid Docker Hub rate limits.
resource "aws_ecr_repository" "gateway" {
  name                 = "gateway"
  image_tag_mutability = "MUTABLE" # Allows CI/CD to overwrite the `:latest` tag on new builds
  force_delete         = true      # Lets `terraform destroy` wipe non-empty repos (never deletes while running)

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "webhook" {
  name                 = "webhook"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "orchestrator" {
  name                 = "orchestrator"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "reviewer" {
  name                 = "reviewer"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "learner" {
  name                 = "learner"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}

resource "aws_ecr_repository" "evaluate" {
  name                 = "evaluate"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  tags = {
    Environment = var.environment
  }
}
