import hashlib
import json
import os
import shutil
import tomllib
from google.oauth2 import service_account
from googleapiclient.discovery import build

# 1. secrets.toml에서 드라이브 설정 읽기
SECRETS_PATH = os.path.join(".streamlit", "secrets.toml")
with open(SECRETS_PATH, "rb") as f:
    secrets = tomllib.load(f)

DRIVE_FOLDER_ID = secrets.get("DRIVE_FOLDER_ID")
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]

if secrets.get("GCP_SERVICE_ACCOUNT_FILE") and os.path.exists(secrets["GCP_SERVICE_ACCOUNT_FILE"]):
    creds = service_account.Credentials.from_service_account_file(
        secrets["GCP_SERVICE_ACCOUNT_FILE"], scopes=SCOPES
    )
else:
    info = json.loads(secrets["GCP_SERVICE_ACCOUNT_JSON"])
    creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)

service = build("drive", "v3", credentials=creds)


def get_drive_md5_map(folder_id, path_prefix=""):
    """구글 드라이브 폴더(하위 폴더 포함)의 모든 파일 MD5 지문 수집"""
    md5_map = {}
    page_token = None

    while True:
        res = service.files().list(
            q=f"'{folder_id}' in parents and trashed = false",
            fields="nextPageToken, files(id, name, mimeType, md5Checksum)",
            pageSize=1000,
            pageToken=page_token,
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        ).execute()

        for item in res.get("files", []):
            name = item["name"]
            full_path = f"{path_prefix}/{name}" if path_prefix else name

            if item["mimeType"] == "application/vnd.google-apps.folder":
                sub_map = get_drive_md5_map(item["id"], full_path)
                for k, v in sub_map.items():
                    md5_map.setdefault(k, []).extend(v)
            elif "md5Checksum" in item:
                md5_map.setdefault(item["md5Checksum"], []).append(full_path)

        page_token = res.get("nextPageToken")
        if not page_token:
            break

    return md5_map


def calc_local_md5(file_path):
    """내 PC 파일의 MD5 지문 계산"""
    h = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    print("구글 드라이브 매뉴얼 목록(MD5)을 불러오는 중...")
    drive_map = get_drive_md5_map(DRIVE_FOLDER_ID)
    total_drive_files = sum(len(v) for v in drive_map.values())
    print(f"완료! 구글 드라이브 파일 총 {total_drive_files}개 확인됨.\n")

    target_dir = input("비교할 내 PC 폴더 경로를 입력(또는 폴더를 드래그) 후 엔터: ").strip().strip('"')
    if not os.path.isdir(target_dir):
        print("폴더를 찾을 수 없습니다. 경로를 다시 확인해 주세요.")
        return

    new_files = []
    dup_files = []

    for root, _, files in os.walk(target_dir):
        for fname in files:
            if fname.lower() in ("desktop.ini", ".ds_store", "thumbs.db"):
                continue
            fpath = os.path.join(root, fname)
            md5 = calc_local_md5(fpath)

            if md5 in drive_map:
                dup_files.append((fpath, drive_map[md5]))
            else:
                new_files.append(fpath)

    print("\n" + "=" * 60)
    print(f"[이미 드라이브에 있는 중복 파일] : {len(dup_files)}개")
    print("=" * 60)
    for local_path, drive_paths in dup_files:
        print(f"- 로컬: {os.path.basename(local_path)}")
        print(f"  → 드라이브 기존 파일: {', '.join(drive_paths)}")

    print("\n" + "=" * 60)
    print(f"[드라이브에 없는 신규 파일] : {len(new_files)}개")
    print("=" * 60)
    for local_path in new_files:
        print(f"- {local_path}")

    if new_files:
        ans = input("\n신규 파일만 '업로드_대기' 폴더로 복사해 모을까요? (y/n): ").strip().lower()
        if ans == "y":
            out_dir = os.path.join(target_dir, "업로드_대기")
            os.makedirs(out_dir, exist_ok=True)
            for src in new_files:
                dst = os.path.join(out_dir, os.path.basename(src))
                # 이름이 겹치면 번호 붙여서 복사
                base, ext = os.path.splitext(dst)
                idx = 1
                while os.path.exists(dst):
                    dst = f"{base}_{idx}{ext}"
                    idx += 1
                shutil.copy2(src, dst)
            print(f"\n복사 완료! -> {out_dir}")
            print("이 폴더 안의 파일들만 구글 드라이브에 올리시면 됩니다.")


if __name__ == "__main__":
    main()