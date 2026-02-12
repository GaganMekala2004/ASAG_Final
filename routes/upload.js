const express = require('express');
const router = express.Router();
const multer = require('multer');
const path = require('path');
const db = require('../db');
const auth = require('../middleware/authMiddleware');
const fs = require('fs');
const { spawn } = require('child_process');
const xlsx = require('xlsx'); 

// --- 1. STORAGE CONFIGURATION ---
const storage = multer.diskStorage({
  destination: (req, file, cb) => {
    let subfolder = 'others';
    if (file.fieldname === 'questionsFile') subfolder = 'questions';
    else if (file.fieldname === 'referenceFile') subfolder = 'reference';
    else if (file.fieldname === 'studentFile') subfolder = 'students';

    const dir = path.join(__dirname, '..', 'uploads', subfolder);
    fs.mkdirSync(dir, { recursive: true });
    cb(null, dir);
  },
  filename: (req, file, cb) => {
    const unique = Date.now() + '-' + Math.round(Math.random() * 1E9);
    cb(null, unique + '-' + file.originalname);
  }
});

const upload = multer({ storage: storage });

const uploadFields = upload.fields([
  { name: 'questionsFile', maxCount: 1 },
  { name: 'referenceFile', maxCount: 1 },
  { name: 'studentFile', maxCount: 1 }
]);

async function saveFileRecord(userId, category, filename, filepath) {
  try {
    await db.query(
      'INSERT INTO files (user_id, category, filename, filepath) VALUES ($1, $2, $3, $4)',
      [userId, category, filename, filepath]
    );
  } catch (err) {
    console.error("DB Save Error:", err);
  }
}

// --- 2. THE MAIN ROUTE: UPLOAD & GRADE ---
router.post('/grade-all', auth, uploadFields, async (req, res) => {
  try {
    // A. Validation
    const files = req.files;
    if (!files || !files.questionsFile || !files.referenceFile || !files.studentFile) {
      return res.status(400).json({ error: 'Missing one or more required files.' });
    }

    const qFile = files.questionsFile[0];
    const rFile = files.referenceFile[0];
    const sFile = files.studentFile[0];

    // B. Save Records
    await saveFileRecord(req.user.id, 'questions', qFile.originalname, qFile.path);
    await saveFileRecord(req.user.id, 'reference', rFile.originalname, rFile.path);
    await saveFileRecord(req.user.id, 'students', sFile.originalname, sFile.path);

    console.log("Files uploaded. Identifying paths...");

    // C. Prepare Paths
    const scriptPath = path.join(__dirname, '..', 'ml_model', 'asag_model.py');

    // --- SAFETY CHECK 1: Does the Python script exist? ---
    if (!fs.existsSync(scriptPath)) {
        console.error("ERROR: Python script not found at", scriptPath);
        return res.status(500).json({ error: "Server Error: AI Model script missing." });
    }

    console.log("Spawning Python process...");

    // D. Spawn Python Process
    // Note: If on Mac/Linux, you might need 'python3' instead of 'python'
    const pythonProcess = spawn('python', [
      scriptPath,
      qFile.path,
      rFile.path,
      sFile.path
    ]);

    let pythonOutput = "";
    let pythonError = "";

    // --- LOGGING: Capture Output ---
    pythonProcess.stdout.on('data', (data) => {
      const msg = data.toString();
      console.log(`[Python Output]: ${msg}`);
      pythonOutput += msg;
    });

    pythonProcess.stderr.on('data', (data) => {
      const msg = data.toString();
      console.error(`[Python Error]: ${msg}`);
      pythonError += msg;
    });

    // --- SAFETY CHECK 2: Catch Start-up Failures ---
    pythonProcess.on('error', (err) => {
        console.error("Failed to start Python process:", err);
        return res.status(500).json({ error: "Failed to execute Python. Is Python installed/added to PATH?", details: err.message });
    });

    // E. Handle Completion
    pythonProcess.on('close', async (code) => {
      if (code === 0) {
        console.log("AI Grading Completed Successfully.");
        
        const sPathObj = path.parse(sFile.path);
        const gradedFilename = `${sPathObj.name}_GRADED.csv`;
        
        res.json({ 
          message: 'Grading Complete!',
          gradedFile: gradedFilename 
        });

      } else {
        console.error(`Python Failed with Exit Code ${code}`);
        console.error("Full Python Error Logs:", pythonError);
        
        // Return JSON error so frontend doesn't get "<!DOCTYPE html>"
        res.status(500).json({ 
            error: 'AI Grading Process Failed', 
            details: pythonError || "Unknown script error" 
        });
      }
    });

  } catch (err) {
    console.error("Server Route Error:", err);
    res.status(500).json({ error: 'Internal Server Error during upload.' });
  }
});

// --- 3. DASHBOARD VIEW ROUTE ---
router.get('/view/:filename', auth, (req, res) => {
    try {
        const filename = req.params.filename;
        const safeFilename = path.basename(filename); 
        
        // Look in 'students' folder
        const filePath = path.join(__dirname, '..', 'uploads', 'students', safeFilename);

        if (!fs.existsSync(filePath)) {
            return res.status(404).json({ error: "Graded file not found." });
        }

        const workbook = xlsx.readFile(filePath);
        const sheetName = workbook.SheetNames[0];
        const sheet = workbook.Sheets[sheetName];
        const jsonData = xlsx.utils.sheet_to_json(sheet);

        res.json(jsonData);

    } catch (err) {
        console.error(err);
        res.status(500).json({ error: "Failed to read graded file." });
    }
});

module.exports = router;