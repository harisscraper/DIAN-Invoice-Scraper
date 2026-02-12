import os
import re
import time
import pandas as pd
import PyPDF2
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
from scrapy.selector import Selector
import undetected_chromedriver as uc
from datetime import datetime
import threading

class DianScraper:
    def __init__(self, download_dir, result_file, status_callback=None):
        self.download_dir = download_dir
        self.result_file = result_file
        self.status_callback = status_callback
        self.driver = None
        self.max_retries = 3
        self.is_running = False
        self.should_stop = False
        self.results = []
        
        os.makedirs(download_dir, exist_ok=True)
    
    def log(self, message, status_type="info"):
        """Send status update to callback"""
        print(f"[{status_type.upper()}] {message}")
        if self.status_callback:
            self.status_callback({
                "message": message,
                "type": status_type,
                "timestamp": datetime.now().strftime("%H:%M:%S")
            })
    
    def create_driver(self):
        """Create Chrome driver with download settings"""
        options = uc.ChromeOptions()
        prefs = {
            "download.default_directory": self.download_dir,
            "download.prompt_for_download": False,
            "download.directory_upgrade": True,
            "safebrowsing.enabled": True
        }
        options.add_experimental_option("prefs", prefs)
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--start-maximized")
        # For server deployment, you might need:
        # options.add_argument("--headless=new")
        # options.add_argument("--no-sandbox")
        # options.add_argument("--disable-dev-shm-usage")
        return uc.Chrome(options=options)
    
    def wait(self, t=20):
        return WebDriverWait(self.driver, t)
    
    def wait_for_cloudflare_success(self, timeout=20):
        def token_present(driver):
            try:
                val = driver.find_element(By.NAME, "cf-turnstile-response").get_attribute("value")
                return val if val else False
            except:
                return False
            finally:
                try:
                    driver.switch_to.default_content()
                except:
                    pass
        
        try:
            self.driver.switch_to.default_content()
            return bool(WebDriverWait(self.driver, timeout).until(token_present))
        except TimeoutException:
            return False
    
    def clean(self, text):
        if not text:
            return None
        return re.sub(
            r'^(Nombre|NIT|Folio|Fecha de emisión(?: de la factura Electrónica)?|Fecha de emisiÃ³n(?: de la factura ElectrÃ³nica)?)\s*:\s*',
            '',
            text.strip(),
            flags=re.I
        )
    
    def safe_get(self, resp, xpath):
        return self.clean(resp.xpath(xpath).get())
    
    def get_latest_pdf(self, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            pdfs = [f for f in os.listdir(self.download_dir) if f.lower().endswith(".pdf")]
            if pdfs:
                return os.path.join(self.download_dir, pdfs[0])
            time.sleep(1)
        return None
    
    def extract_from_pdf(self, pdf_path):
        try:
            with open(pdf_path, "rb") as f:
                reader = PyPDF2.PdfReader(f)
                text = "\n".join(page.extract_text() or "" for page in reader.pages)
            
            emails = list(set(re.findall(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', text)))
            email = emails[0] if emails else None
            
            forma_pago = re.search(r'Forma de pago:\s*(.+)', text)
            forma_pago = forma_pago.group(1).strip() if forma_pago else None
            
            fecha_vencimiento = re.search(r'Fecha de Vencimiento:\s*(\d{2}/\d{2}/\d{4})', text)
            fecha_vencimiento = fecha_vencimiento.group(1) if fecha_vencimiento else None
            
            numero_factura = re.search(r'Número de Factura:\s*([A-Z0-9\-]+)', text)
            numero_factura = numero_factura.group(1) if numero_factura else None
            
            return numero_factura, forma_pago, fecha_vencimiento, email
        except Exception as e:
            self.log(f"PDF extraction error: {e}", "error")
            return None, None, None, None
    
    def process_id(self, _id):
        """Process a single ID"""
        self.driver.get("https://catalogo-vpfe.dian.gov.co/User/SearchDocument")
        
        self.wait().until(EC.presence_of_element_located((By.ID, "DocumentKey"))).send_keys(_id)
        
        if not self.wait_for_cloudflare_success():
            raise Exception("Cloudflare not solved")
        
        self.log(f"Captcha passed for {_id}")
        
        self.wait().until(EC.element_to_be_clickable(
            (By.XPATH, '//button[contains(@class,"search-document")]'))
        ).click()
        
        self.wait().until(EC.presence_of_element_located((By.CLASS_NAME, "cufe-text")))
        resp = Selector(text=self.driver.page_source)
        
        data = {
            "CUFE": self.safe_get(resp, '//span[@class="cufe-text"]/text()[2]'),
            "NOMBRE EMISOR": self.safe_get(resp, '//span[contains(.,"DATOS DEL EMISOR")]/following::text()[contains(.,"Nombre:")][1]'),
            "NIT EMISOR": self.safe_get(resp, '//span[contains(.,"DATOS DEL EMISOR")]/following::text()[contains(.,"NIT:")][1]'),
            "NOMBRE RECEPTOR": self.safe_get(resp, '//span[contains(.,"DATOS DEL RECEPTOR")]/following::text()[contains(.,"Nombre")][1]'),
            "NIT RECEPTOR": self.safe_get(resp, '//span[contains(.,"DATOS DEL RECEPTOR")]/following::text()[contains(.,"NIT:")][1]'),
            "Fecha Emision": self.safe_get(resp, '//text()[contains(.,"Fecha de emisión")]'),
            "Legitimo Tenedor Actual": self.safe_get(resp, '//span[contains(.,"DATOS DEL EMISOR")]/following::text()[contains(.,"Nombre:")][1]'),
            "Factura": None,
            "Monto": None,
            "Fecha Vencimiento": None,
            "Correo Comprador": None,
            "Forma de Pago": None,
        }
        
        rows = resp.xpath('//div[@id="container1"]//tbody/tr')
        for i in range(5):
            data[f"Evento{i+1}"] = self.safe_get(rows[i], './td[1]/text()') if i < len(rows) else None
            data[f"Fecha{i+1}"] = self.safe_get(rows[i], './td[3]/text()') if i < len(rows) else None
        
        monto_raw = resp.xpath('//text()[contains(.,"Total:")]').get()
        data["Monto"] = int(re.sub(r"[^\d]", "", monto_raw)) if monto_raw else None
        
        if not self.wait_for_cloudflare_success():
            raise Exception("Cloudflare blocked PDF")
        
        download_btn = self.wait(10).until(EC.element_to_be_clickable((By.CLASS_NAME, "downloadLink")))
        download_btn.click()
        
        pdf_file = self.get_latest_pdf()
        if pdf_file:
            factura, forma_pago, fecha_vencimiento, email = self.extract_from_pdf(pdf_file)
            try:
                os.remove(pdf_file)
            except:
                pass
            
            data["Factura"] = factura
            data["Forma de Pago"] = forma_pago
            data["Fecha Vencimiento"] = fecha_vencimiento
            data["Correo Comprador"] = email
        else:
            self.log("PDF not downloaded", "warning")
        
        return data
    
    def save_results(self):
        """Save all results to Excel"""
        if self.results:
            df = pd.DataFrame(self.results)
            df.to_excel(self.result_file, index=False)
            self.log(f"Results saved to {self.result_file}")
    
    def process_all(self, ids_list):
        """Process all IDs from the list"""
        self.is_running = True
        self.should_stop = False
        self.results = []
        
        total = len(ids_list)
        processed = 0
        failed = 0
        
        try:
            self.driver = self.create_driver()
            self.log(f"Starting processing of {total} IDs")
            
            for idx, _id in enumerate(ids_list):
                if self.should_stop:
                    self.log("Processing stopped by user", "warning")
                    break
                
                attempt = 0
                success = False
                
                while attempt < self.max_retries and not success:
                    try:
                        self.log(f"Processing {_id} ({idx+1}/{total}) - Attempt {attempt+1}")
                        data = self.process_id(_id)
                        data["Input_ID"] = _id
                        data["Status"] = "Success"
                        self.results.append(data)
                        success = True
                        processed += 1
                        self.log(f"✓ Completed: {_id}", "success")
                        
                    except Exception as e:
                        self.log(f"✗ Attempt {attempt+1} failed for {_id}: {str(e)}", "error")
                        attempt += 1
                        
                        # Restart driver on failure
                        try:
                            self.driver.quit()
                        except:
                            pass
                        
                        if attempt < self.max_retries:
                            self.driver = self.create_driver()
                
                if not success:
                    failed += 1
                    self.results.append({
                        "Input_ID": _id,
                        "Status": "Failed",
                        "Error": f"Failed after {self.max_retries} attempts"
                    })
                    self.log(f"❌ Skipped after {self.max_retries} retries: {_id}", "error")
                
                # Save intermediate results
                self.save_results()
            
        except Exception as e:
            self.log(f"Fatal error: {str(e)}", "error")
        
        finally:
            try:
                self.driver.quit()
            except:
                pass
            
            self.is_running = False
            self.save_results()
            self.log(f"Processing complete. Success: {processed}, Failed: {failed}", "success")
        
        return {
            "total": total,
            "processed": processed,
            "failed": failed,
            "result_file": self.result_file
        }
    
    def stop(self):
        """Stop processing"""
        self.should_stop = True
        self.log("Stop requested...", "warning")