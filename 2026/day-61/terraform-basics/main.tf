terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

# Configure the AWS Provider
provider "aws" {
  region = "us-west-2"
}

# Task 3: Globally Unique S3 Bucket
resource "aws_s3_bucket" "my_bucket" {
  bucket = "vrushali-s3-bucket-2026"
}

# Task 4: EC2 Instance Setup (Oregon Region)
resource "aws_instance" "my_instance" {
  ami           = "ami-029a761f237195c2c" # Amazon Linux 2023 Kernel-6.1
  instance_type = "t3.micro"

  tags = {
    Name = "TerraWeek-Modified"
  }
}
